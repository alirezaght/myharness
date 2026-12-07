"""Versioned factual fresh context and independent counterexample assessment."""

import al_artifacts as A
import al_behavior_observations as O
import al_proof_json as J
import al_scope as S
import al_task
from al_schema import refuse
from al_counterexample_search import validate_counterexample_search, require_unblocked_comparison


def enabled(st):
    return "proof_admission" in st


def initialize(st, review):
    if not enabled(st):
        return
    from al_verification_authority import authority_binding, document_binding

    authority = authority_binding(st)
    if authority is None:
        refuse("new review requires admitted verification authority")
    review.update(
        schema_version=2,
        kind="review-session-v2",
        verification_authority={"hash": authority["hash"], "artifact": authority["artifact"]},
        document_hash=document_binding(st)["hash"],
    )


@S.decision
def validate_review_lineage(st, review, packet=None):
    from al_verification_authority import authority_binding, document_binding
    from al_task_editorial import editorial_bridge

    if not enabled(st):
        if review["task_hash"] != al_task.task_hash(st):
            refuse("legacy review task changed")
        return None
    if review.get("schema_version") != 2 or review.get("kind") != "review-session-v2":
        refuse("new-origin review cannot downgrade its versioned authority binding")
    authority = authority_binding(st)
    expected = {"hash": authority["hash"], "artifact": authority["artifact"]} if authority else None
    if review.get("verification_authority") != expected or expected is None:
        refuse("review verification authority changed")
    document = review["document_hash"]
    if (
        review["task_hash"] != document
        or review["candidate"]["fingerprint"] != S.candidate_fingerprint(st)
    ):
        refuse("review candidate/original document differs")
    if packet is not None:
        editorial_bridge(st, document, document_binding(st)["hash"], authority["hash"])
        if (
            packet.get("schema_version") != 2
            or packet.get("kind") != "review-packet-v2"
            or packet.get("verification_authority") != expected
            or packet.get("review_id") != review["id"]
            or packet.get("candidate_hash") != review["candidate"]["fingerprint"]
            or packet.get("task_hash") != packet.get("document_hash")
        ):
            refuse("review packet authority/candidate/document differs")
        editorial_bridge(st, document, packet["document_hash"], authority["hash"])
        document = packet["document_hash"]
    return editorial_bridge(st, document, document_binding(st)["hash"], authority["hash"])


@S.decision
def factual_evidence(st):
    import al_ledger as L

    fields = {
        "id",
        "area",
        "kind",
        "tier",
        "run",
        "argv",
        "cwd",
        "scope",
        "sources",
        "env",
        "status",
        "exit",
        "counts",
        "log",
        "log_sha256",
        "reservation",
        "pid",
        "started_at",
        "ended_at",
        "fp_before",
        "fp_after",
        "execution_receipt",
        "execution_association",
        "execution_projection_digest",
        "setup",
        "execution_stage",
        "gate_stage",
        "action_cache",  # a reused result names the run where it originally executed (issue #26)
    }
    return [
        dict(
            {key: value for key, value in entry.items() if key in fields},
            validity={"verdict": L.entry_verdict(st, entry)[0]},
        )
        for entry in L.ledger(st)["entries"]
    ]


# What the evidence ledger keeps for the runtime alone: storage, process and cleanup bookkeeping.
# The comparison sees every other field of every entry (notes, reconciliations, interruptions,
# scope changes, invalidations ...) plus each verdict with its reason (#184).
RUNTIME_BOOKKEEPING = {"cleanup", "process", "pid", "owner_pid", "reservation"}
RUNTIME_BOOKKEEPING_PREFIXES = ("storage", "recipe_assignment")


def comparison_evidence(st):
    import al_ledger as L

    ledger = L.ledger(st)
    out = {key: value for key, value in ledger.items() if key != "entries"}
    rows = []
    for entry in ledger["entries"]:
        verdict, why = L.entry_verdict(st, entry)
        row = {key: value for key, value in entry.items()
               if key not in RUNTIME_BOOKKEEPING and not key.startswith(RUNTIME_BOOKKEEPING_PREFIXES)}
        row["validity"] = {"verdict": verdict, **({"reason": why} if why else {})}
        rows.append(row)
    out["entries"] = rows
    return out


def review_view(behavior):
    """The behavior section as a reviewer reads it (#184): the same obligations, criteria and
    observed facts, without what the runtime already checked before including them. Each
    observation's binding (candidate, run, authority) and obligation revision were validated
    against this run (`validate_observation`), and an assertion location's source hash against
    the file. Artifact references stay complete, so a reviewer can cite them as they are."""
    out = dict(behavior)
    obligations = dict(behavior["obligations"])
    if isinstance(obligations.get("content"), dict):
        obligations["content"] = {k: v for k, v in obligations["content"].items() if k not in {"authorship", "binding"}}
    out["obligations"] = obligations
    rows = []
    for observation in behavior.get("observations", []):
        content = {k: v for k, v in observation["content"].items()
                   if k not in {"binding", "obligation_revision", "schema_version", "kind"}}
        if isinstance(content.get("assertion_locations"), list):
            content["assertion_locations"] = [
                {k: v for k, v in row.items() if k != "source_sha256"} if isinstance(row, dict) else row
                for row in content["assertion_locations"]]
        rows.append({"artifact": observation["artifact"], "content": content})
    out["observations"] = rows
    out["runtime_validated"] = ("each observation's binding, obligation revision and source hashes were validated "
                                "against this run before inclusion; full artifacts are at their stored paths")
    return out


def report_fields(stage):
    required = {
        "schema_version",
        "kind",
        "review_id",
        "stage",
        "reviewer_role",
        "model",
        "invocation_id",
        "candidate_hash",
        "task_hash",
        "packet_hash",
        "inspected_artifacts",
        "criteria",
        "findings",
        "status",
        "verification_authority_hash",
        "document_hash",
        "attempt_id",
        "effort",
        "policy_digest",
    }
    optional = {"blocking", "nonblocking", "core", "tests", "both", "assessments", "plan_defects", "invariants"}
    if stage == "fresh":
        required.add("counterexample_search")
    else:
        required.update({"prior_resolutions", "plan_defects", "assessments"})
    return required, optional - required


def authoring_guidance():
    return {'locations': 'Existing repo-relative bare file or file:line>0; no ranges. Non-code: '
                  '{artifact,explanation}.',
     'artifact_references': 'Hash-checked arrays of six-field refs: '
                            'id,kind,sha256,stored_path,source,captured_at; id=sha256.',
     'rollout': 'applicable,reason; if true: '
                'expand_contract,deployment_order,aggregator_environment,consumer_deployment,dlq_redrive. '
                'Each: status EVIDENCED|NOT_APPLICABLE,reason; EVIDENCED: nonempty artifacts refs.',
     'ui': 'applicable,reason; if true: '
           'browser,viewport,functional_checks,alignment_observations,ux_observations,artifacts refs; '
           'all nonempty. If the host cannot attach or drive a browser: status UNVERIFIED with '
           'host_limitation (the exact host error) and attempted; reported, never passed.',
     'invariants': 'Only current authority IDs; empty registry => [].',
     'counterexamples': 'Retain blocked fresh proof and omit counterexample_search. For prior_resolutions, copy id and '
                        'source from the prior finding; supply status and rationale. Fixed requires locations and evidence.',
     'placeholders': 'Complete template placeholders; literal FILL: is allowed. See review.md and '
                     'schemas.'}


def packet(st, data):
    if not enabled(st):
        return data
    return _versioned_packet(st, data)


@S.decision
def _versioned_packet(st, data):
    # A moving candidate retries the read with the original packet inputs.
    data = dict(data)
    review = st["review"]
    validate_review_lineage(st, review)
    from al_rework_recovery_contract import lineage
    if 'rework_recovery' in st and ('rework_recovery_lineage' not in data or data['rework_recovery_lineage']!=lineage(st)):
        refuse('fresh/comparison recovery lineage missing or changed')
    from al_verification_authority import document_binding

    document_hash = document_binding(st)["hash"]
    data.update(
        schema_version=2,
        kind="review-packet-v2",
        document_hash=document_hash,
        task_hash=document_hash,
        verification_authority=review["verification_authority"],
        behavior=review_view(O.behavior_packet(st)),
        report_authoring_guidance=authoring_guidance(),
    )
    if data["stage"] == "compare":
        data["evidence"] = comparison_evidence(st)
    if data["stage"] == "fresh":
        # Never expose notes, arbitrary ledger metadata, implementation plans or
        # earlier findings to the independently invoked fresh reviewer.
        data["report_authoring_guidance"]["counterexamples"] = (
            "For execution claims cite the observed check in executed_check and evidence. Found/blocked requires an open criterion blocker and CHANGES_REQUIRED. "
            "Missing proof: comparison, correction with predeclared check, verification, fresh review.")
        data["evidence"] = factual_evidence(st)
        data["amendments"] = [
            {"artifact": entry["artifact"], "content": J.read(entry["artifact"])}
            for entry in st["amendments"]
        ]
        data.pop("escapes", None)
        # Reused results stay visible to the fresh reviewer through each entry's action_cache origin.
        data.pop("reused_results", None)
        allowed = {
            "attempt",
            "schema_version",
            "kind",
            "review_id",
            "stage",
            "candidate_hash",
            "task_hash",
            "task_package",
            "amendments",
            "candidate",
            "evidence",
            "gates",
            "document_hash",
            "verification_authority",
            "behavior",
            "rework_recovery_lineage",
            "reserved_finding_ids",
            "report_authoring_guidance",
        }
        # Checks AL did not verify (#17) are reviewer-visible notes that never block.
        if set(data) - {"unverified"} != allowed:
            refuse("fresh review context contains unsupported inputs")
    from al_requirement_bindings import validate
    authority = J.read(review["verification_authority"]["artifact"])
    rows = data["evidence"] if data["stage"] == "fresh" else data["evidence"]["entries"]
    guidance = data["report_authoring_guidance"]
    guidance["report_ids"] = {
        group: [{"id": item["id"], "requirement": validate(st, item)} for item in authority[group]]
        for group in ("criteria", "invariants")
    }
    import al_ledger as L
    planned = L.ledger(st)['plan']
    guidance["planned_evidence"] = [{"id": row["id"], "area": row["area"]} for row in rows
                                   if row["validity"]["verdict"] == "VALID" and row["area"] in planned
                                   and planned[row["area"]]["tier"] in ("focused", "broad")]
    guidance["traceability"] = ("Use the report_ids IDs, not their displayed requirement text. "
        "Prefer the planned_evidence checks that demonstrate the claim; all ledger verdicts remain in evidence. "
        "Gate execution and artifact hashes are separate from criterion evidence. "
        "inspected_artifacts contains SHA-256 strings for artifacts actually inspected.")
    return data


def validate_report(st, report, stage, packet_value):
    if not enabled(st):
        return
    required, optional = report_fields(stage)
    if not isinstance(report,dict):
        refuse("version-two Architect report must be an object")
    if type(report.get("schema_version")) is not int or report.get("schema_version")!=2 or report.get("kind")!="architect-review-report-v2":
        refuse("modern Architect report requires schema_version 2 and kind architect-review-report-v2; cannot downgrade its schema")
    missing=required-report.keys();extra=set(report)-required-optional
    if missing or extra:
        refuse("invalid closed version-two Architect report: missing="+str(sorted(missing))+" extra="+str(sorted(extra)))
    validate_review_lineage(st, st["review"], packet_value)
    if (
        report["document_hash"] != packet_value["document_hash"]
        or report["verification_authority_hash"] != packet_value["verification_authority"]["hash"]
    ):
        refuse("report does not retain issued document/authority provenance")
    if stage == "fresh":
        if "prior_resolutions" in report or any(
            "resolution" in finding for finding in report["findings"]
        ):
            refuse("fresh report cannot contain any resolution keys")
        if report.get("plan_defects"):
            refuse("fresh reviewer has no implementation-plan comparison context")
        validate_counterexample_search(st, report, packet_value)
    else:
        require_unblocked_comparison(st, report)


def retain_lineage(st, sid, report_ref, stage):
    packet_ref = st["review"]["packets"][stage]
    bridge = validate_review_lineage(st, st["review"], A.read_json(packet_ref))
    if bridge and bridge["overlay_refs"]:
        value = {
            "schema_version": 1,
            "kind": "review-editorial-validation-v1",
            "review_id": st["review"]["id"],
            "stage": stage,
            "packet": packet_ref,
            "report": report_ref,
            "candidate_fingerprint": st["review"]["candidate"]["fingerprint"],
            "lineage": bridge,
        }
        ref = J.snapshot(sid, value, value["kind"])
        st["review"].setdefault("editorial_validations", []).append(ref)
