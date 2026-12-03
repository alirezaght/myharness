# Residual implementation risk

Use the same source-bound assessment in Harness and standalone AL. Harness: `harness classify TASK --assessment FILE --repo REPOSITORY`. AL: `classify SMALL|STANDARD|COMPLEX --designer no|yes --assessment-file FILE` with the ordinary implementer and reason arguments.

```json
{"schema_version":1,"scope":"local","existing_pattern":true,"behavior_clear":true,"hard_parts":[],"pseudocode_benefit":"","evidence":[{"path":"src/example.py","sha256":"CURRENT_SHA256","reason":"Existing implementation pattern inspected"}],"reason":"Local change follows the existing validation flow."}
```

`scope` is local, feature or cross_component. `hard_parts` is an explicit array, empty when no new difficult design remains. Each hard part has kind (algorithm, invariant, protocol, concurrency, transaction, state-machine, security, distributed or domain), new_design (boolean), and a specific description that names the algorithm, invariant or protocol. A description that argues only from breadth (files, services, modules) or defect counts is refused. COMPLEX needs a new hard part and a substantive pseudocode benefit. Existing difficult code alone is insufficient. Source evidence must be current regular repository files; hashes are SHA-256 of raw bytes. The example is a template, never evidence.

Harness records the assessment after raised material questions/decisions are resolved. It maps SMALL to simple interview depth, preserves developer overrides, exposes stale source/clarification and includes current evidence in the immutable AL handoff. A stale recorded assessment requires reassessment before handoff. Without one, initial keyword-free depth remains provisional and AL evaluates the task independently.

Examples: wording changes, one validation guard, and changing an existing retry policy parameter are SMALL; an ordinary feature using established components is STANDARD; designing new concurrent idempotency or transaction semantics with coupled invariants can be COMPLEX. A missing product choice is a clarification question. No target quota or automatic downgrade applies.

## When one component relies on another to finish a repair

Use the existing assessment's optional `repair_design` object once inspected evidence
shows this dependency. Supply nonempty strings for `outcome` (the action), `owner`,
`trigger` (when the facts are available), `dependency` (the extra interaction),
`mitigation` (the narrow patch and residual failure), `tradeoff` (cost and
recommendation), and `verification` (an observable distinguishing case). Bind the
claims to the assessment's ordinary source evidence. This takes at least STANDARD
on assessed routes. A local repair uses the existing assessment unchanged.

On direct runs, pass `--assessment-file FILE` to `step --start --route full` or to `classify`.
For a new coordination defect during manual rework, pass the same assessment to
`rework --assessment-file FILE`; AL routes it to the Architect even if the
proposed diff fits in one file. Present the comparison before authorizing a patch.

When a failed check or later CI follow-up uncovers a coordination defect during
a writer dispatch, return a `design` blocker with the source paths and evidence
before repair edits. The read-only Architect issues the comparison. The owner
sees any material scope question with the proposal; the original writer receives
the decision under its existing file ownership. A structural defect discovered
on LIGHT moves to STANDARD. A demonstrated local bug remains with the same writer.
Manual rework records the comparison and its source check at decision time.
