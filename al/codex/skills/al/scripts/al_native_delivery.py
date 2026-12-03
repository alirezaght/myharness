"""Authenticate a freshly issued native writer result before normal step consumption."""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

import al_codex_native as N
import al_models
from al_schema import refuse


def policy_paths():
    context = sys.modules.get('_al_run_pin_context')
    if context is not None:
        from installer.runtime_pin import verified_manifest
        pin_root, manifest = verified_manifest(Path(context.storage) / 'pins', context.transaction['pin'], readonly=True)
        origin = Path(manifest['distribution_identity']['source_root'])
        from installer.validator_origin import capture
        for resource in ('SKILL.md', 'roles/al-engineer.toml'):
            name = manifest['resource_map'][resource]
            expected = manifest['complete_file_manifest'][name]
            for path in (pin_root / 'payload' / name, origin / name):
                _, state = capture(path)
                if dict(state, kind='file') != expected or path.stat().st_nlink != 1:
                    raise N.CodexDeliveryError('native policy differs from verified pin resource ' + resource)
    else:
        origin = Path(__file__).resolve().parents[4]
    return origin / 'codex/skills/al/SKILL.md', origin / 'codex/agents/al-engineer.toml'


def binding(st, dispatch):
    skill, role = policy_paths()
    return {"mode": "native-final", "dispatch": dispatch["id"], "attempt": dispatch["attempt"],
            "writer": dispatch["writer"], "role": dispatch["role"], "run_id": st["run_id"],
            "repository": st["identity"]["root"],
            "native_home": str(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")),
            "skill_path": str(skill), "role_profile_path": str(role),
            "skill_sha256": hashlib.sha256(skill.read_bytes()).hexdigest(),
            "role_profile_sha256": hashlib.sha256(role.read_bytes()).hexdigest(),
            "prompt_sha256": hashlib.sha256(Path(dispatch["prompt"]).read_bytes()).hexdigest()}


def verify(st, dispatch, agent, raw):
    """Receipt files are hints only: independently authenticate native transcripts and exact bytes."""
    try:
        issued = dispatch["delivery"]
        if issued != binding(st, dispatch) or dispatch.get("capture") != "final-message":
            raise N.CodexDeliveryError("issued native delivery binding changed")
        root, prompt = Path(st["identity"]["root"]), Path(dispatch["prompt"])
        native_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        sessions = native_home / "sessions"
        if (native_home.resolve() != native_home or not native_home.is_relative_to(Path.home())
                or sessions.resolve() != sessions or sessions.is_relative_to(root)
                or root.is_relative_to(sessions)):
            raise N.CodexDeliveryError("native transcripts must be independent of the checkout")
        prefix = prompt.parent / dispatch["id"]
        journal = json.loads(prefix.with_name(prefix.name + "-codex-launch.json").read_bytes())
        receipt = json.loads(prefix.with_name(prefix.name + "-codex-result.json").read_bytes())
        if (journal.get("delivery") != issued or receipt.get("delivery") != issued
                or receipt.get("agent_id") != agent or receipt.get("result_sha256") != hashlib.sha256(raw).hexdigest()
                or prefix.with_name(prefix.name + "-codex-launch.exit").read_text().strip() != "0"):
            raise N.CodexDeliveryError("native completion does not match the issued writer and result")
        role = dispatch["agent"]
        slot = al_models.POLICY[dispatch["role"]]["primary"]
        profile = {"model": slot["slug"], "model_reasoning_effort": slot["effort"], "sandbox_mode": slot["sandbox"]}
        parent = receipt["parent_id"]
        N.native_transcript(sessions, parent, not_before=dispatch["at"])
        N.native_transcript(sessions, agent, not_before=dispatch["at"])
        if (journal.get("skill_path") != issued["skill_path"]
                or journal.get("role_profile_path") != issued["role_profile_path"]):
            raise N.CodexDeliveryError("native policy paths differ from the protected runtime origin")
        skill, role_path = Path(issued["skill_path"]), Path(issued["role_profile_path"])
        if any(path.resolve() != path or path.is_relative_to(root) for path in (skill, role_path)):
            raise N.CodexDeliveryError("native role policy must be outside the writer checkout")
        N.verify_launcher(sessions, parent, role, root, profile, offset=journal["offset"],
                          followup_target=journal["target"], skill_path=skill, role_profile_path=role_path)
        parent_completion(N.native_transcript(sessions, parent), journal["offset"], bool(dispatch.get("resume")))
        rows = N.native_transcript(sessions, agent)
        if dispatch.get("resume"):
            source = rows[0]["payload"].get("source", {}).get("subagent", {}).get("thread_spawn", {})
            if journal["target"] != source.get("agent_path"):
                raise N.CodexDeliveryError("native continuation target is not the issued writer")
        elif journal["offset"] != 0 or journal["target"] is not None:
            raise N.CodexDeliveryError("fresh delivery cannot use a resumed launcher")
        turns = {row["payload"].get("turn_id") for row in rows if row.get("type") == "turn_context"}
        if not N.exact_prompt_read_indexes(rows, prompt, root, agent, turns):
            raise N.CodexDeliveryError("native writer did not read the exact issued prompt")
        authored, _ = N.native_receipt(sessions, parent, agent, role, root, profile, prompt)
        # The host stores a single JSON block verbatim, allowing only the standard Markdown fence.
        if not isinstance(authored, str):
            raise N.CodexDeliveryError("native writer has no final result")
        text = authored.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
        text = fenced[1] if fenced else text
        if raw != text.encode():
            raise N.CodexDeliveryError("result bytes differ from the authenticated native final message")
        if dispatch.get("resume") and dispatch["resume"] != agent:
            raise N.CodexDeliveryError("warm writer identity changed")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        refuse("native writer delivery refused: " + str(exc))


def parent_completion(rows, offset, warm):
    """A writable exit marker cannot stand in for the current trusted launcher turn's success."""
    launch_tool = 'followup_task' if warm else 'spawn_agent'
    launches = [index for index, row in enumerate(rows) if index >= offset
                and row.get('type') == 'response_item'
                and row.get('payload', {}).get('type') in {'function_call', 'custom_tool_call'}
                and row['payload'].get('namespace') == 'collaboration'
                and row['payload'].get('name') == launch_tool]
    if len(launches) != 1:
        raise N.CodexDeliveryError('native launcher invocation is ambiguous')
    launch = launches[0]
    contexts = [row['payload'] for row in rows[:launch + 1] if row.get('type') == 'turn_context']
    turn = contexts[-1].get('turn_id') if contexts else None
    if not isinstance(turn, str) or not turn:
        raise N.CodexDeliveryError('native launcher current turn is unavailable')
    done = []
    current_turn = turn
    for row in rows[launch + 1:]:
        payload = row.get('payload', {})
        if row.get('type') == 'turn_context':
            current_turn = payload.get('turn_id')
        if row.get('type') != 'event_msg' or payload.get('turn_id', current_turn) != turn:
            continue
        kind = payload.get('type')
        if kind in {'turn_aborted', 'turn_failed', 'turn.failed', 'task_failed', 'error'}:
            raise N.CodexDeliveryError('native launcher current turn failed or was interrupted')
        if kind == 'task_complete':
            done.append(payload)
    if len(done) != 1:
        raise N.CodexDeliveryError('native launcher current turn has no unambiguous successful completion')
