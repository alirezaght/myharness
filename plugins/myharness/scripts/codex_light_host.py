"""Codex native role handoff through an isolated launch session."""

import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import time
import tomllib
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse


class CodexDeliveryError(ValueError):
    """The host cannot authenticate or complete a native role delivery."""


class PendingHostDispatch(CodexDeliveryError):
    """A verified role-host refusal retained for the active AL supervisor."""

    def __init__(self, handback):
        self.handback = handback
        super().__init__("native AL role dispatch requires supervisor handback")


AL_ROLE_REFUSAL = (
    "Dispatch refused. The `al-architect` role is available only through the `$al` skill. "
    "No child was spawned."
)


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


def fresh_child_sessions(sessions, parent, started_at):
    """Check native dated session records from this launch window; uncertainty fails closed."""
    candidates = []
    def scan(directory):
        try:
            return list(os.scandir(directory))
        except OSError as exc:
            raise CodexDeliveryError("native child session directory is unreadable") from exc

    def numeric_directory(entry):
        if not entry.name.isdigit():
            return False
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                raise CodexDeliveryError("native dated session directory is invalid")
        except OSError as exc:
            raise CodexDeliveryError("native dated session directory is unreadable") from exc
        return True

    for year in scan(sessions):
        if not numeric_directory(year):
            continue
        for month in scan(year.path):
            if not numeric_directory(month):
                continue
            for day in scan(month.path):
                if not numeric_directory(day):
                    continue
                for entry in scan(day.path):
                    if not entry.name.endswith(".jsonl"):
                        continue
                    path = Path(entry.path)
                    try:
                        stat = path.stat()
                    except OSError as exc:
                        raise CodexDeliveryError(
                            "native child session evidence is unreadable"
                        ) from exc
                    if stat.st_mtime < started_at:
                        continue
                    try:
                        resolved = path.resolve()
                    except OSError as exc:
                        raise CodexDeliveryError(
                            "native child session evidence is unreadable"
                        ) from exc
                    if resolved != path or stat.st_nlink != 1:
                        raise CodexDeliveryError("fresh native session evidence is aliased")
                    try:
                        with path.open(encoding="utf-8") as stream:
                            first = stream.readline(262145)
                        if not first.endswith("\n") or len(first) > 262144:
                            raise CodexDeliveryError("fresh native session metadata is incomplete")
                        row = json.loads(first)
                        if not isinstance(row, dict) or not isinstance(
                            row.get("payload", {}), dict
                        ):
                            raise CodexDeliveryError("fresh native session metadata is malformed")
                        meta = row.get("payload", {})
                        top_parent = meta.get("parent_thread_id")
                        source = meta.get("source", {})
                        subagent = source.get("subagent", {}) if isinstance(source, dict) else {}
                        thread_spawn = (
                            subagent.get("thread_spawn", {})
                            if isinstance(subagent, dict)
                            else {}
                        )
                        source_parent = (
                            thread_spawn.get("parent_thread_id")
                            if isinstance(thread_spawn, dict)
                            else None
                        )
                        if top_parent == parent or source_parent == parent:
                            if top_parent != parent or source_parent != parent:
                                raise CodexDeliveryError(
                                    "native child parent association is inconsistent"
                                )
                            if not isinstance(meta.get("id"), str) or not isinstance(
                                meta.get("agent_role"), str
                            ):
                                raise CodexDeliveryError("native child identity is incomplete")
                            candidates.append(meta["id"])
                    except CodexDeliveryError:
                        raise
                    except (OSError, ValueError, AttributeError) as exc:
                        raise CodexDeliveryError(
                            "fresh native session metadata is unreadable"
                        ) from exc
    return candidates


def exact_role_refusal(rows):
    """Recognize only the explicit completed AL Architect access refusal."""
    if not rows or any(
        not isinstance(row, dict) or not isinstance(row.get("payload", {}), dict)
        for row in rows
    ):
        raise CodexDeliveryError("native launcher transcript is malformed")
    calls = [
        row["payload"] for row in rows
        if row.get("type") == "response_item"
        and row.get("payload", {}).get("type") in ("function_call", "custom_tool_call")
    ]
    messages = []
    for row in rows:
        payload = row.get("payload", {})
        if row.get("type") == "response_item" and payload.get("type") == "message":
            if payload.get("role") == "assistant" and payload.get("phase") == "final_answer":
                messages.append(payload)
    task_done = [
        row["payload"] for row in rows
        if row.get("type") == "event_msg"
        and row.get("payload", {}).get("type") == "task_complete"
    ]
    if calls or len(messages) != 1 or len(task_done) != 1:
        return None
    content = messages[0].get("content", [])
    if not isinstance(content, list) or any(not isinstance(part, dict) for part in content):
        raise CodexDeliveryError("native launcher refusal content is malformed")
    texts = [part.get("text") for part in content if part.get("type") == "output_text"]
    final = task_done[0].get("last_agent_message")
    if texts == [AL_ROLE_REFUSAL] and final == AL_ROLE_REFUSAL:
        return AL_ROLE_REFUSAL
    return None


def native_transcript(sessions, identifier, *, not_before=None):
    if not isinstance(identifier, str) or str(uuid.UUID(identifier)) != identifier:
        raise CodexDeliveryError("Codex did not supply a canonical native thread ID")
    matches = list(sessions.glob(f"*/*/*/*-{identifier}.jsonl"))
    if len(matches) != 1:
        raise CodexDeliveryError("the native transcript is unavailable or ambiguous")
    path = matches[0]
    if path.resolve() != path or path.stat().st_nlink != 1:
        raise CodexDeliveryError("aliased native transcript")
    if not_before is not None and path.stat().st_mtime < not_before:
        raise CodexDeliveryError("launcher transcript predates this dispatch")
    rows = events(path)
    if not rows:
        raise CodexDeliveryError("native transcript is empty")
    return rows


def require_independent_transcripts(sessions, meta):
    roots = meta.get("runtime_workspace_roots", [])
    if not isinstance(roots, list) or any(
        sessions.resolve().is_relative_to(Path(path).resolve()) for path in roots
    ):
        raise CodexDeliveryError("native transcript location overlaps a workspace root")


def expected_al_skill_read(skill_path):
    path = str(Path(skill_path).resolve())
    command = "cat " + shlex.quote(path)
    return (
        "text(await tools.exec_command({cmd:"
        + json.dumps(command)
        + ',"max_output_tokens":7500}))\n'
    )


def is_packaged_al_skill_read(input_text, skill_path):
    """Accept only a literal read of the installed AL skill through the native wrapper."""
    pattern = re.compile(
        r'^text\s*\(\s*await\s+tools\.exec_command\s*\(\s*\{\s*'
        r'cmd\s*:\s*("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')\s*'
        r'(?:,\s*(?:(?:"max_output_tokens")|(?:max_output_tokens))\s*:\s*(\d+)\s*)?'
        r'\}\s*\)\s*\)\s*\n?$'
    )
    match = pattern.fullmatch(input_text or "")
    if not match:
        return False
    literal, raw_budget = match.groups()
    try:
        command = json.loads(literal) if literal.startswith('"') else ast.literal_eval(literal)
        budget = int(raw_budget) if raw_budget is not None else None
    except (ValueError, TypeError):
        return False
    return (
        (budget is None or 1 <= budget <= 1_000_000)
        and command == "cat " + shlex.quote(str(Path(skill_path).resolve()))
    )


def verify_launcher(
    sessions,
    parent,
    role,
    root,
    profile,
    *,
    offset=0,
    followup_target=None,
    skill_path=None,
    role_profile_path=None,
    allow_legacy=False,
):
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
    indexed_calls = [
        (index + offset, row["payload"])
        for index, row in enumerate(rows[offset:])
        if row.get("type") == "response_item"
        and row.get("payload", {}).get("type") in ("function_call", "custom_tool_call")
    ]
    calls = [call for _, call in indexed_calls]
    launch_tool = "followup_task" if followup_target else "spawn_agent"
    has_skill_tool = any(
        call.get("type") == "custom_tool_call" and call.get("name") == "exec"
        for call in calls
    )
    if allow_legacy and not has_skill_tool:
        skill_path = None
        role_profile_path = None
    packaged_profile = None
    if role_profile_path is not None:
        path = Path(role_profile_path)
        if path.name != role + ".toml" or not path.is_file():
            raise CodexDeliveryError("native role profile path is not the packaged role profile")
        try:
            with path.open("rb") as stream:
                packaged_profile = tomllib.load(stream)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise CodexDeliveryError("packaged native role profile is unreadable") from exc
        if any(
            packaged_profile.get(key) != profile.get(key)
            for key in ("model", "model_reasoning_effort", "sandbox_mode")
        ):
            raise CodexDeliveryError("loaded role profile changed during native dispatch")
    skill_reads = []
    list_calls = []
    for index, call in indexed_calls:
        if call.get("type") == "custom_tool_call" and call.get("name") == "exec":
            if skill_path is None or call.get("namespace") is not None:
                raise CodexDeliveryError("launcher used an unapproved skill-loading tool")
            if not is_packaged_al_skill_read(call.get("input"), skill_path):
                raise CodexDeliveryError("launcher read outside the packaged AL skill")
            skill_reads.append((index, call))
            continue
        if call.get("namespace") == "clock" and call.get("name") == "sleep":
            try:
                arguments = json.loads(call.get("arguments", "null"))
            except (TypeError, ValueError) as exc:
                raise CodexDeliveryError("invalid native supervision backoff") from exc
            if (
                not isinstance(arguments, dict)
                or set(arguments) != {"duration_ms"}
                or type(arguments["duration_ms"]) is not int
                or not 10000 <= arguments["duration_ms"] <= 60000
            ):
                raise CodexDeliveryError("invalid native supervision backoff")
            continue
        if call.get("namespace") != "collaboration" or call.get("name") not in (
            launch_tool, "wait_agent", "wait", "list_agents"
        ):
            raise CodexDeliveryError("launcher called a tool outside native role delivery and wait")
        if call.get("name") == "list_agents":
            list_calls.append((index, call))
    requires_skill = skill_path is not None and not followup_target
    if len(skill_reads) > 1 or (requires_skill and len(skill_reads) != 1):
        raise CodexDeliveryError("launcher did not load exactly the packaged AL skill")
    launch_calls = [
        (index, call) for index, call in indexed_calls if call.get("name") == launch_tool
    ]
    if skill_reads and launch_calls and skill_reads[0][0] >= launch_calls[0][0]:
        raise CodexDeliveryError("launcher must load the AL skill before native role dispatch")
    if len(list_calls) > 1 or any(
        json.loads(call.get("arguments", "null")) != {} for _, call in list_calls
    ):
        raise CodexDeliveryError("launcher made an unsupported agent inventory query")
    if list_calls and skill_path is None:
        raise CodexDeliveryError("legacy launcher cannot query the agent inventory")
    if list_calls and launch_calls and list_calls[0][0] <= launch_calls[0][0]:
        raise CodexDeliveryError("launcher queried agents before dispatching its assigned role")
    for index, call in list_calls:
        outputs = [
            row["payload"] for row in rows[index + 1 :]
            if row.get("type") == "response_item"
            and row.get("payload", {}).get("type") == "function_call_output"
            and row["payload"].get("call_id") == call.get("call_id")
        ]
        if len(outputs) != 1:
            raise CodexDeliveryError("agent inventory query did not complete unambiguously")
    for index, call in skill_reads:
        outputs = [
            row["payload"] for row in rows[index + 1 :]
            if row.get("type") == "response_item"
            and row.get("payload", {}).get("type") == "custom_tool_call_output"
            and row["payload"].get("call_id") == call.get("call_id")
        ]
        successful_outputs = []
        if len(outputs) == 1:
            blocks = outputs[0].get("output", [])
            if isinstance(blocks, list):
                for block in blocks:
                    if not isinstance(block, dict) or not isinstance(block.get("text"), str):
                        continue
                    try:
                        result = json.loads(block["text"])
                    except ValueError:
                        continue
                    if isinstance(result, dict) and result.get("exit_code") == 0:
                        successful_outputs.append(result.get("output", ""))
        if (
            len(successful_outputs) != 1
            or not isinstance(successful_outputs[0], str)
            or "name: al" not in successful_outputs[0]
            or "$al <task>" not in successful_outputs[0]
        ):
            raise CodexDeliveryError("packaged AL skill did not load successfully")
    if followup_target:
        followups = [json.loads(c["arguments"]) for c in calls if c["name"] == launch_tool]
        if len(followups) != 1 or followups[0].get("target") != followup_target:
            raise CodexDeliveryError("launcher did not re-enter exactly the authorized warm role")
        return
    spawns = [json.loads(c["arguments"]) for c in calls if c["name"] == "spawn_agent"]
    wanted = {
        "agent_type": role,
        "fork_turns": "none",
    }
    if len(spawns) != 1 or any(spawns[0].get(k) != v for k, v in wanted.items()):
        raise CodexDeliveryError("launcher did not make exactly one policy-matched native spawn")
    for key in ("model", "reasoning_effort"):
        if key not in spawns[0]:
            if packaged_profile is None:
                raise CodexDeliveryError("native role model must be explicit or packaged")
        elif spawns[0][key] != profile["model" if key == "model" else "model_reasoning_effort"]:
            raise CodexDeliveryError("native role model or effort did not match its profile")


def native_command_read(item, event, child, root):
    """Authenticate one native command event as a completed literal cat read."""
    if (
        event.get("type") != "item_completed"
        or event.get("thread_id") != child
        or not isinstance(event.get("turn_id"), str)
        or not event["turn_id"]
        or not isinstance(item, dict)
        or item.get("type") != "CommandExecution"
        or item.get("source") != "unified_exec_startup"
        or item.get("status") != "completed"
        or type(item.get("exit_code")) is not int
        or item["exit_code"] != 0
        or not isinstance(item.get("id"), str)
        or not item["id"]
        or not isinstance(item.get("cwd"), str)
        or not isinstance(item.get("aggregated_output"), str)
    ):
        return None
    try:
        url = urlparse(item["cwd"])
        if url.scheme != "file" or url.netloc not in ("", "localhost"):
            return None
        cwd = Path(unquote(url.path)).resolve()
        command = item.get("command")
        parsed = item.get("parsed_cmd")
        if (
            cwd != root
            or not isinstance(command, list)
            or len(command) != 3
            or Path(command[0]).name not in {"zsh", "bash", "sh"}
            or command[1] != "-lc"
            or not isinstance(command[2], str)
            or not isinstance(parsed, list)
            or len(parsed) != 1
        ):
            return None
        parts = shlex.split(command[2])
        if (
            len(parts) != 2
            or parts[0] != "cat"
            or command[2] != "cat " + shlex.quote(parts[1])
            or parsed[0]
            != {"type": "read", "cmd": command[2], "name": Path(parts[1]).name, "path": parts[1]}
        ):
            return None
        return parts[1], event["turn_id"], item["aggregated_output"], item["id"]
    except (OSError, ValueError, TypeError):
        return None


def exact_prompt_output_matches(output, reads, prompt_text):
    """Pair the native read output with the text delivered by its outer tool call."""
    if output.get("type") != "custom_tool_call_output" or output.get("error"):
        return False
    raw = output.get("output")
    if isinstance(raw, str):
        delivered = raw
    elif isinstance(raw, list) and len(raw) == 2 and all(
        isinstance(block, dict) and block.get("type") == "input_text"
        and isinstance(block.get("text"), str)
        for block in raw
    ):
        if not re.fullmatch(
            r"Script completed\nWall time:?\s+[0-9.eE+-]+ seconds\nOutput:\n",
            raw[0]["text"],
        ):
            return False
        delivered = raw[1]["text"]
    else:
        return False
    if delivered.encode("utf-8") == prompt_text.encode("utf-8"):
        return bool(reads) and all(read[2] == prompt_text for read in reads)
    try:
        result = json.loads(delivered)
    except ValueError:
        return False
    if isinstance(result, dict):
        return bool(
            type(result.get("exit_code")) is int
            and result["exit_code"] == 0
            and result.get("output") == prompt_text
        )
    if isinstance(result, list):
        matches = []
        for entry in result:
            value = entry.get("value") if isinstance(entry, dict) else None
            if isinstance(entry, dict) and entry.get("status") == "fulfilled" and isinstance(value, dict):
                if (
                    type(value.get("exit_code")) is int
                    and value["exit_code"] == 0
                    and value.get("output") == prompt_text
                ):
                    matches.append(value["output"])
        return len(matches) == len(reads) and bool(matches)
    return False


def exact_prompt_read_indexes(rows, prompt, root, child, turn_ids):
    prompt_path = Path(prompt)
    try:
        if prompt_path.is_symlink() or prompt_path.resolve() != prompt_path:
            return []
        if prompt_path.stat().st_nlink != 1 or not prompt_path.is_file():
            return []
        prompt_text = prompt_path.read_bytes().decode("utf-8")
        relative = prompt_path.relative_to(root).as_posix()
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    calls = {}
    outputs = {}
    duplicate_calls = set()
    duplicate_outputs = set()
    matched_item_ids = set()
    for index, row in enumerate(rows):
        payload = row.get("payload", {})
        if row.get("type") != "response_item":
            continue
        call_id = payload.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        if payload.get("type") == "custom_tool_call":
            if call_id in calls:
                duplicate_calls.add(call_id)
            else:
                calls[call_id] = (index, payload)
        elif payload.get("type") == "custom_tool_call_output":
            if call_id in outputs:
                duplicate_outputs.add(call_id)
            else:
                outputs[call_id] = (index, payload)
    verified = []
    for call_id, (call_index, call) in calls.items():
        output_entry = outputs.get(call_id)
        if (
            call.get("name") == "exec"
            and call.get("namespace") is None
            and call_id not in duplicate_calls
            and call_id not in duplicate_outputs
            and output_entry is not None
            and output_entry[0] > call_index
        ):
            native_events = []
            for row in rows[call_index + 1 : output_entry[0]]:
                payload = row.get("payload", {})
                item = payload.get("item", {})
                if (
                    row.get("type") == "event_msg"
                    and payload.get("type") == "item_completed"
                    and isinstance(item, dict)
                    and item.get("type") == "CommandExecution"
                ):
                    native_events.append((payload, item))
            prompt_reads = []
            seen_item_ids = set()
            for event, item in native_events:
                read = native_command_read(item, event, child, root)
                if read is None or read[1] not in turn_ids:
                    continue
                path = Path(read[0])
                target = path if path.is_absolute() else root / path
                try:
                    is_prompt = target == prompt_path
                    if not is_prompt:
                        continue
                    allowed_path = (
                        not prompt_path.is_symlink()
                        and prompt_path.resolve() == prompt_path
                        and prompt_path.stat().st_nlink == 1
                        and read[2].encode("utf-8") == prompt_path.read_bytes()
                    )
                except OSError:
                    allowed_path = False
                if not allowed_path:
                    continue
                if read[3] in seen_item_ids or read[3] in matched_item_ids:
                    return []
                seen_item_ids.add(read[3])
                matched_item_ids.add(read[3])
                prompt_reads.append(read)
            if (
                prompt_reads
                and len({read[1] for read in prompt_reads}) == 1
                and all(read[2].encode("utf-8") == prompt_path.read_bytes() for read in prompt_reads)
                and exact_prompt_output_matches(
                    output_entry[1], prompt_reads, prompt_text
                )
            ):
                verified.append((output_entry[0], prompt_reads[0][1]))
    return verified


def successful_prompt_output(output, heading):
    if output.get("type") not in ("function_call_output", "custom_tool_call_output"):
        return False
    raw = output.get("output")
    if not isinstance(raw, str):
        return False
    try:
        result = json.loads(raw)
    except ValueError:
        return bool(
            output.get("type") == "function_call_output"
            and re.fullmatch(r"Process exited with code 0\nOutput:\n.*", raw, re.DOTALL)
            and heading in raw.split("\nOutput:\n", 1)[1]
        )
    return bool(
        isinstance(result, dict)
        and type(result.get("exit_code")) is int
        and result["exit_code"] == 0
        and isinstance(result.get("output"), str)
        and heading in result["output"]
    )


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
    turn_ids = {turn.get("turn_id") for turn in turns if isinstance(turn.get("turn_id"), str)}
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
    reads = []
    for index, row in enumerate(rows):
        payload = row.get("payload", {})
        if (
            row.get("type") == "response_item"
            and payload.get("type") in ("function_call_output", "custom_tool_call_output")
            and payload.get("call_id") in call_ids
            and payload.get("call_id")
            and successful_prompt_output(payload, heading)
        ):
            reads.append(index)
    exact_reads = exact_prompt_read_indexes(rows, prompt, root, child, turn_ids)
    reads.extend(index for index, _ in exact_reads)
    if not reads:
        raise CodexDeliveryError("no successful read of the issued dispatch path was recorded")
    if exact_reads:
        exact_turns = {turn_id for _, turn_id in exact_reads}
        if len(exact_turns) != 1:
            raise CodexDeliveryError("issued prompt read is ambiguous across native turns")
        read_turn = next(iter(exact_turns))
        last_read_index = max(index for index, _ in exact_reads)
        done = [
            row["payload"]
            for row in rows[last_read_index + 1 :]
            if row.get("type") == "event_msg"
            and row.get("payload", {}).get("type") == "task_complete"
            and row["payload"].get("turn_id") == read_turn
        ]
        if len(done) != 1:
            raise CodexDeliveryError("native role completion was missing or ambiguous in its read turn")
    else:
        done = [
            r["payload"]
            for r in rows[max(reads) + 1 :]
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
        skill = self.plugin / "vendor/al/codex/skills/al/SKILL.md"
        request = (
            "$al\n"
            f"Continue the existing protected run {self.session_id} in {self.root}. "
            "Use the installed myharness AL skill at "
            f"{skill}. Load it using this exact native tool input:\n"
            f"{expected_al_skill_read(skill)}"
            "Do not start a new run or generate a new plan. "
            f"The exact issued dispatch is {identifier}; {launch}"
            "Keep this launcher alive until the actual role finishes, "
            "then report its child identity. "
            "Prefer native completion notifications where available. Do not query list_agents. "
            "If a blocking wait is required, use collaboration.wait_agent with timeout_ms=60000. "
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
            recorded_prompt_hash = json.loads(
                launch_record.read_text(encoding="utf-8")
            ).get("prompt_sha256")
            current_prompt_hash = hashlib.sha256(prompt.read_bytes()).hexdigest()
        except (OSError, ValueError, TypeError) as exc:
            raise CodexDeliveryError("issued prompt binding is unreadable") from exc
        if recorded_prompt_hash != current_prompt_hash:
            raise CodexDeliveryError("issued prompt changed during native delivery")
        verify_launcher(
            self.sessions,
            parents[0],
            role,
            self.root,
            profile,
            offset=offset,
            followup_target=target,
            skill_path=self.plugin / "vendor/al/codex/skills/al/SKILL.md",
            role_profile_path=self.plugin / "vendor/al/codex/agents" / (role + ".toml"),
            allow_legacy=recover,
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
