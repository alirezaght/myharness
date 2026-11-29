"""Mandatory new-run proof admission bound to independent bootstrap origin."""

import json
import sys

import al_artifacts as A
import al_models as M
import al_runtime_resources as R
from al_schema import refuse


ADMITTED_FIELDS = {"authority", "packet", "report", "obligations"}

FIELDS = {
    "schema_version",
    "kind",
    "status",
    "initialization",
    "original_task_hash",
    "requirement_lineage_hash",
    "runtime_pin",
    "verifier_policy",
    "planning_occurrence",
    "invalidation_generation",
}


def context():
    value = sys.modules.get("_al_run_pin_context")
    if value is None:
        refuse("new candidate commands require the protected managed alctl run launcher")
    return value


def require_dispatch():
    context()


def policy():
    value = {
        "id": "al-proof-policy",
        "version": 1,
        "runtime_implementation": R.implementation_digest(),
        "models": M.POLICY,
    }
    return {
        "id": value["id"],
        "version": value["version"],
        "digest": A.digest(json.dumps(value, sort_keys=True, allow_nan=False).encode()),
    }


def occurrence(st):
    values = [i for i, value in enumerate(st["phase_occurrences"]) if value["phase"] == "PLANNING"]
    if not values:
        refuse("proof admission requires an actual planning occurrence")
    return values[-1]


def initialize(st):
    from installer.runtime_pin_initialization import initialize as publish
    from al_task import revision_hashes

    origin = context()
    transaction = origin.transaction
    supplied = {
        "schema_version": transaction["schema_version"],
        "kind": "proof-admission-initialization-v" + str(transaction["schema_version"]),
        "repository_identity": transaction["repository_identity"],
        "session_id": st["session_id"],
        "run_id": st["run_id"],
        "original_task_package": st["task_package"],
        "requirement_lineage_hash": revision_hashes(st)[-1],
        "runtime_pin": transaction["pin"],
        "verifier_policy": policy(),
        "planning_occurrence": occurrence(st),
    }
    from installer.runtime_pin_transaction import layout_fields
    supplied.update({k: transaction[k] for k in layout_fields(transaction)})
    try:
        transaction, initial = publish(transaction, supplied)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        refuse("new-run proof initialization failed: " + str(exc))
    origin.transaction = transaction
    st["task_package"] = initial["original_task_package"]
    A.read(st["task_package"])
    st["runtime_origin"] = {
        key: transaction[key]
        for key in (
            "kind",
            "schema_version",
            "run_id",
            "publication_transaction",
            "pin",
            "initialization",
        )
    }
    st["runtime_origin"].update({k: transaction[k] for k in layout_fields(transaction)})
    st["proof_admission"] = {
        "schema_version": 1,
        "kind": "proof-admission-v1",
        "status": "pending",
        "initialization": transaction["initialization"],
        "original_task_hash": initial["original_task_package"]["sha256"],
        "requirement_lineage_hash": initial["requirement_lineage_hash"],
        "runtime_pin": transaction["pin"],
        "verifier_policy": initial["verifier_policy"],
        "planning_occurrence": occurrence(st),
        "invalidation_generation": 0,
    }

    from al_implementation import binding
    st['implementation_readiness'] = {'schema_version': 1, 'binding': binding(st),
        'task_id': None, 'paths': [], 'obligations': ['coverage and proof readiness not inspected']}
    from al_inherited_lineage import verification_debt
    st['implementation_readiness']['obligations'] += verification_debt(st)
    st['operational_issues'] = {}


def validate(st):
    if "runtime_origin" not in st and "proof_admission" not in st:
        # Existing original issuers and fixed read-only legacy validators retain
        # their old contract. No new candidate public command selects it.
        return
    from installer.runtime_pin_initialization import read_initialization
    from al_task import revision_hashes

    origin = context()
    from al_inherited_lineage import validate as inherited_validate
    inherited_validate(st)
    try:
        initial = read_initialization(origin.transaction)
        admission = st["proof_admission"]
        if (
            set(admission)
            != (FIELDS | ADMITTED_FIELDS if admission.get("status") == "admitted" else FIELDS)
            or type(admission["schema_version"]) is not int
            or admission["schema_version"] != 1
            or admission["kind"] != "proof-admission-v1"
            or admission["status"] not in {"pending", "admitted"}
            or admission["initialization"] != origin.transaction["initialization"]
            or admission["original_task_hash"] != initial["original_task_package"]["sha256"]
            or st["task_package"] != initial["original_task_package"]
            or admission["runtime_pin"] != initial["runtime_pin"]
            or admission["verifier_policy"] != initial["verifier_policy"]
            or policy() != initial["verifier_policy"]
            or admission["requirement_lineage_hash"] != revision_hashes(st)[-1]
            or type(admission["planning_occurrence"]) is not int
            or not 0 <= admission["planning_occurrence"] < len(st["phase_occurrences"])
            or st["phase_occurrences"][admission["planning_occurrence"]]["phase"] != "PLANNING"
            or type(admission["invalidation_generation"]) is not int
            or admission["invalidation_generation"] < 0
        ):
            raise ValueError(
                "proof admission differs from immutable initialization/current lineage"
            )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        refuse("invalid mandatory proof admission: " + str(exc))
    if admission["status"] == "admitted":
        from al_verification_authority import authority_binding

        current = st.get("planning_authorship", {})
        if any(admission[key] != current.get(key) for key in ("packet", "report", "obligations")):
            refuse("admission differs from retained Architect planning provenance")
        authority_binding(st)


def require_admitted(st):
    from al_inherited_lineage import require_recovery_complete
    require_recovery_complete(st)
    validate(st)
    if st.get("proof_admission", {}).get("status") == "pending":
        import al_light
        if al_light.active(st):
            # The light route (#184) has no planning admission: its light authority (the criteria
            # and the task package hash) must be current instead. Every other check below applies.
            al_light.authority(st)
        else:
            from al_recovery_guidance import refuse_guided
            refuse_guided(st, "proof admission pending; admitted Architect planning obligations are required. "
                          "If proof repair is blocked, use writer start --id ID --role ROLE --files PATHS "
                          "--degraded --reason TEXT for scoped tracked work after SPEC_READY/classification "
                          "and gate planning. This records writers/evidence; it never admits proof or approval.",
                          prerequisite="planning")

    # Refresh only already planned rule changes before reconstructing coverage.
    # Unplanned sources and incomplete discovery still refuse admission.
    from al_gate_refresh import refresh
    currency = refresh(st)
    from al_service_coverage import coverage_guidance, require_ready
    if not currency["current"]:
        if "drift_paths" in currency:
            # Moving inputs while a writer edits are not a reason to replan.
            from al_writers import refuse_sibling_drift, _active
            refuse_sibling_drift(None, currency["drift_paths"], _active(st))
        import al_artifacts as A
        manifest = A.read_json(st["gate_manifests"][-1]) if st.get("gate_manifests") else None
        refuse("current gate obligations require replanning: " + str(currency["reasons"])
               + "\n" + coverage_guidance(currency.get("coverage_gaps", []), manifest))
    require_ready(st,current=True)
    if any(v['state'] != 'Resolved' for v in st.get('operational_issues', {}).values()):
        refuse('final proof has unresolved operational issues')
    if st.get('implementation_readiness'):
        st['implementation_readiness']['obligations'] = []


def prepare_save(st, previous=None):
    if "proof_admission" not in st:
        return
    from al_task import revision_hashes

    admission = st["proof_admission"]
    if admission.get("status")=="admitted" and previous and previous.get("proof_admission",{}).get("status")=="pending":
        # Incomplete coverage is verification debt, not an admission refusal:
        # final proof, review and approval still enforce it (require_admitted).
        from al_service_coverage import record_obligations
        record_obligations(st,current=True)
    if st.get('implementation_readiness'):
        from al_implementation import binding
        value = st['implementation_readiness']
        if value['binding'] != binding(st):
            value['binding'] = binding(st)
            value['obligations'] = sorted(set(value['obligations'] + ['requirement revision changed; revalidate proof']))
    lineage = revision_hashes(st)[-1]
    rerouted = bool(
        previous
        and previous.get("proof_admission", {}).get("status") == "admitted"
        and any(previous.get(key) != st.get(key) for key in ("classification", "designer_required"))
    )
    if lineage != admission["requirement_lineage_hash"] or rerouted:
        st["proof_admission"] = {key: admission[key] for key in FIELDS}
        st["proof_admission"].update(
            status="pending",
            requirement_lineage_hash=lineage,
            planning_occurrence=occurrence(st),
            invalidation_generation=admission["invalidation_generation"] + 1,
        )


def require_implementation_ready(st, *, task_id=None, paths=()):
    from al_implementation import require_ready
    return require_ready(st, task_id=task_id, paths=paths)
