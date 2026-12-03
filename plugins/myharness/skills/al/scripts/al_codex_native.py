"""Codex native role handoff through an isolated launch session."""

import ast
import json
import os
import re
import shlex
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


