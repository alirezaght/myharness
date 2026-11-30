"""Drive routine LIGHT steps from a native host with named-role support."""

ROUTINE_ROLES = {"writer": "al-engineer", "review-light": "al-architect"}


def drive_light(step, complete, initial, *, dispatch_limit=8, recover=None):
    """Advance protected LIGHT stops while the host can deliver native results.

    step accepts CLI arguments for the same protected run and returns its
    structured stop. complete receives an issued dispatch, including its
    native role, prompt and resume binding, and returns (agent_id, result_path).
    The host must persist delivery by (run identity, dispatch ID), reconnect to
    it after interruption, and supply actual native IDs. A None result path
    means the agent used the protected inbox. No callback may grant approval.

    Stop at any owner input, product correction, operational dispatch, or
    exhausted dispatch budget. Pass the original stop back for supervision.
    """
    stop = initial
    submitted = set()
    for _ in range(dispatch_limit):
        if stop["stop"] != "DISPATCH" or len(stop["dispatches"]) != 1:
            break
        dispatch = stop["dispatches"][0]
        if (dispatch.get("route") != "light"
                or ROUTINE_ROLES.get(dispatch["stage"]) != dispatch["role"]
                or (dispatch.get("requires_supervision")
                    and not (dispatch.get("stored_inbox") and dispatch["id"] == recover))
                or (dispatch["stage"] == "writer" and dispatch.get("resume_dispatch"))):
            break
        dispatch_id = dispatch["id"]
        if dispatch_id in submitted or (recover is not None and not submitted and dispatch_id != recover):
            break
        agent_id, result = complete(dispatch)
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("the host must return the actual native agent ID")
        args = ["--dispatch", dispatch_id, "--agent-id", agent_id]
        if result is not None:
            args.extend(["--result", result])
        stop = step(args)
        submitted.add(dispatch_id)
    return stop
