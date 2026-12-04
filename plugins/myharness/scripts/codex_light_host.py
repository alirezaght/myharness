"""Codex native role handoff through an isolated launch session."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor/al/codex/skills/al/scripts"))

from al_codex_native import (  # noqa: E402, F401 (public host verification helpers)
    AL_ROLE_REFUSAL,
    CodexDeliveryError,
    PendingHostDispatch,
    events,
    exact_prompt_output_matches,
    exact_prompt_read_indexes,
    exact_role_refusal,
    expected_al_skill_read,
    fresh_child_sessions,
    is_packaged_al_skill_read,
    native_child,
    native_command_read,
    native_receipt,
    native_transcript,
    require_independent_transcripts,
    successful_prompt_output,
    verify_launcher,
)


class CodexHost:
    def __init__(self, executable, root, plugin, parse_report, *, session_id=None):
        self.executable = executable
        self.root = root.resolve()
        self.plugin = plugin
        self.parse_report = parse_report
        self.session_id = session_id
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

    @staticmethod
    def _issued_policy(delivery):
        if delivery is None:
            return None
        return tuple(
            delivery[key]
            for key in (
                "skill_path",
                "skill_sha256",
                "role_profile_path",
                "role_profile_sha256",
            )
        )

    def _policy_paths(self, dispatch):
        delivery = dispatch.get("delivery")
        if not delivery:
            return (
                self.plugin / "vendor/al/codex/skills/al/SKILL.md",
                self.plugin / "vendor/al/codex/agents" / (dispatch["agent"] + ".toml"),
            )
        paths = []
        for field in ("skill", "role_profile"):
            path = Path(delivery[field + "_path"])
            if (
                path.resolve() != path
                or path.is_relative_to(self.root)
                or not path.is_file()
                or path.stat().st_nlink != 1
                or hashlib.sha256(path.read_bytes()).hexdigest() != delivery[field + "_sha256"]
            ):
                raise CodexDeliveryError("issued protected native policy is changed or unsafe")
            paths.append(path)
        return tuple(paths)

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
        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise CodexDeliveryError("Codex role dispatch requires its existing AL session ID")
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

        skill, profile_path = self._policy_paths(dispatch)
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
            "-c",
            f"agents.{role}.description="
            + json.dumps(f"Named {role} for this protected AL dispatch."),
        ]
        if role != "al-engineer":
            args.extend(["-c", 'approval_policy="never"'])
        previous_parent = target = None
        offset = 0
        delivery = dispatch.get("delivery")
        policy = self._issued_policy(delivery)
        skill_instruction = (
            f"Use the installed myharness AL skill at {skill}. "
            f"Load it using this exact native tool input:\n{expected_al_skill_read(skill)}"
        )
        if warm:
            previous_parent, _, target, previous_policy = self.continuations[warm]
            if previous_policy is not None and policy != previous_policy:
                raise CodexDeliveryError(
                    "issued policy changed for the authenticated warm launcher"
                )
            if previous_policy is not None:
                skill_instruction = (
                    "Continue under the same packaged AL skill already loaded by this launcher. "
                )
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
            "$al\n"
            f"Continue the existing protected run {self.session_id} in {self.root}. "
            f"{skill_instruction}"
            "Do not start a new run or generate a new plan. "
            f"The exact issued dispatch is {identifier}; {launch}"
            "Keep this launcher alive until the actual role finishes, "
            "then report its child identity. "
            "Prefer native completion notifications where available. Do not query list_agents. "
            "If a blocking wait is required, use collaboration.wait_agent with timeout_ms=300000. Native updates wake it early. "
            "A progress message or wait timeout is not completion: do not immediately re-wait. "
            "Use clock.sleep with duration_ms=60000 to await native notifications before another "
            "blocking wait. On a completion notification, finish without another wait "
            "or inventory. "
            "Do not interrupt or replace the child. If completion cannot be observed within the "
            "900-second launcher budget, report the limitation and retain the handoff "
            "for recovery. "
            "Use only the packaged AL skill read, this native dispatch or resume, bounded native "
            "waits and clock.sleep. Do not edit the repository, "
            "run other "
            "shell or file tools, or send external reports. "
            "The original supervisor will verify, capture, and submit the child's result. "
            "Do not write a result in its place or change the protected run. "
            "If that model or role is unavailable, state the actual limitation."
        )
        epoch = time.time()
        with journal.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "dispatch": identifier,
                    "agent_type": role,
                    "started_at": epoch,
                    "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
                    "delivery": dispatch.get("delivery"),
                    "skill_path": str(skill),
                    "role_profile_path": str(profile_path),
                    "offset": offset,
                    "target": target,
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
        messages = events(stdout)
        if not warm and role == "al-architect":
            refusal = self._pending_host_refusal(messages, role, profile, epoch)
            if refusal:
                parent, exact = refusal
                raise PendingHostDispatch(
                    {
                        "kind": "al-role-host-handback-v1",
                        "status": "PENDING_HOST_DISPATCH",
                        "dispatch": identifier,
                        "role": role,
                        "parent_session": parent,
                        "repository": str(self.root),
                        "prompt": str(prompt),
                        "launch_journal": str(journal),
                        "refusal": exact,
                        "child_spawned": False,
                        "result_recorded": False,
                        "next_action": (
                            "The active $al supervisor should reconcile outstanding work, "
                            "verify role readiness, and dispatch this retained prompt "
                            "on the same run."
                        ),
                    }
                )
        return self._deliver(
            dispatch,
            profile,
            messages,
            epoch,
            elapsed_seconds=time.monotonic() - started,
            previous_parent=previous_parent,
            offset=offset,
            target=target,
        )

    def _pending_host_refusal(self, messages, role, profile, epoch):
        """Return a handback only for a complete, exact, zero-child AL refusal."""
        if role != "al-architect" or profile.get("sandbox_mode") != "read-only":
            return None
        if not messages or any(not isinstance(row, dict) for row in messages):
            raise CodexDeliveryError("Codex launcher event stream is malformed")
        parents = [row["thread_id"] for row in messages if row.get("type") == "thread.started"]
        completed = [row for row in messages if row.get("type") == "turn.completed"]
        if (
            len(parents) != 1
            or len(completed) != 1
            or messages[-1].get("type") != "turn.completed"
            or any(row.get("type") in ("error", "turn.failed") for row in messages)
        ):
            return None
        agent_messages = []
        for row in messages:
            item = row.get("item", {})
            if row.get("type") == "item.completed" and not isinstance(item, dict):
                raise CodexDeliveryError("Codex launcher agent message is malformed")
            if row.get("type") == "item.completed" and item.get("type") == "agent_message":
                agent_messages.append(item)
        if len(agent_messages) != 1 or agent_messages[0].get("text") != AL_ROLE_REFUSAL:
            return None
        parent = parents[0]
        rows = native_transcript(self.sessions, parent, not_before=epoch)
        header = rows[0]
        if not isinstance(header, dict) or not isinstance(header.get("payload"), dict):
            raise CodexDeliveryError("launcher session metadata is malformed")
        meta = header["payload"]
        if (
            header["type"] != "session_meta"
            or meta.get("id") != parent
            or meta.get("session_id") != parent
            or meta.get("source") not in ("exec", "cli")
            or not isinstance(meta.get("cwd"), str)
            or Path(meta["cwd"]).resolve() != self.root
        ):
            return None
        require_independent_transcripts(self.sessions, meta)
        refusal = exact_role_refusal(rows)
        if refusal is None:
            return None
        if fresh_child_sessions(self.sessions, parent, epoch):
            raise CodexDeliveryError(
                "role-host refusal had a child session; inspect retained evidence"
            )
        return parent, refusal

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
        launch_record = prompt.parent / (dispatch["id"] + "-codex-launch.json")
        try:
            recorded_prompt_hash = json.loads(launch_record.read_text(encoding="utf-8")).get(
                "prompt_sha256"
            )
            current_prompt_hash = hashlib.sha256(prompt.read_bytes()).hexdigest()
        except (OSError, ValueError, TypeError) as exc:
            raise CodexDeliveryError("issued prompt binding is unreadable") from exc
        if json.loads(launch_record.read_bytes()).get("delivery") != dispatch.get("delivery"):
            raise CodexDeliveryError("issued delivery mode changed during native execution")
        if recorded_prompt_hash != current_prompt_hash:
            raise CodexDeliveryError("issued prompt changed during native delivery")
        skill, profile_path = self._policy_paths(dispatch)
        verify_launcher(
            self.sessions,
            parents[0],
            role,
            self.root,
            profile,
            offset=offset,
            followup_target=target,
            skill_path=skill,
            role_profile_path=profile_path,
            allow_legacy=recover,
        )
        child = warm or native_child(self.sessions, parents[0], role, epoch)
        authored, usage = native_receipt(
            self.sessions, parents[0], child, role, self.root, profile, prompt
        )
        child_meta = native_transcript(self.sessions, child)[0]["payload"]
        agent_path = child_meta["source"]["subagent"]["thread_spawn"].get("agent_path")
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
        if role != "al-engineer" or dispatch.get("delivery"):
            if recover and role == "al-engineer":
                raise CodexDeliveryError(
                    "native final writer delivery cannot recover an old attempt"
                )
            report = self.parse_report(authored)
            if dispatch.get("delivery"):
                data["delivery"] = dispatch["delivery"]
                data["result_sha256"] = hashlib.sha256(report.encode()).hexdigest()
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
        if isinstance(agent_path, str) and agent_path.startswith("/root/"):
            if warm:
                policy = self.continuations[warm][3]
            else:
                policy = None if recover else self._issued_policy(dispatch.get("delivery"))
            self.continuations[child] = (parents[0], role, agent_path, policy)
        return child, str(result) if result.is_file() else None
