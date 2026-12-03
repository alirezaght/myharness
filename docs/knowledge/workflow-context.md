# Knowledge workflow context

These additions use the existing authenticated tools and local Knowledge store.
They provide observations and format feedback; they grant no execution, approval,
completion or writer authority. Full Knowledge K1–K9 acceptance remains separate.

## Assignment observation

`await_assignment` retains its existing Supervisor, ReadOnly, Assigned and Pending
behavior. `registered_assignment` describes only the caller's recorded agent and
AL task: agent ID/status, AL task ID/status, `task_revision`, files and graph
revision, plus the distinct outer `harness_task_id`, execution ID and epoch ID.
Its status is `available`, `not_registered` or `unavailable`. Missing registration
never falls back to a task mentioned in a prompt. `task_revision` is observational;
it is not the writer admission revision or permission to modify those files.
The response also describes `knowledge_contribution_contract`.

## Operation receipts and immutable context

Successful `knowledge_query` responses include `receipt_id` for that operation's
persisted receipt. Identical queries can return the same `bundle_hash` with
different receipts. `knowledge_explain` returns its own new receipt and the
explained bundle hash. Investigation/checkpoint consumers use the returned ID,
not the latest receipt for a matching hash. Failed publication returns no
successful receipt reference.

`receipt_id` and `bundle_hash` are transport metadata outside the immutable payload.
The payload hash is SHA256 of its canonical JSON. The byte budget reserves the
fixed receipt presentation overhead. Existing two-argument `ContextBundle`
construction remains supported without a receipt field.

## Evidence derivations

New assertions include `derivation_parents`: full assertion IDs discovered and
validated during parent closure. These fields participate in byte fitting and the
immutable payload hash. They are evidence dependencies, separate from architecture
traversal `paths`.

Explanations return `derivation` with direct parent IDs, child-to-parent edges,
parent assertions and their citations from the authorized bundle. Status is
`complete`, `incomplete`, or `unavailable-budget`. Every exposed endpoint belongs
to that bundle and remains subject to current scope, purge, revocation and evidence
checks. Legacy bundles use actual stored relationships within their bundle;
unavailable closure never becomes an invented complete empty graph. Legacy bytes
and hashes are not rewritten. Explanation responses remain bounded by the bundle's
response budget, at most 32 KiB; optional excerpts may be truncated to fit.

## Contribution feedback

`submit_output` publishes the exact named report first, then returns advisory
`knowledge_contribution` feedback for those bytes:

```json
{"contract_version":1,"status":"ready","issues":[],"truncated":false}
```

Statuses are `ready`, `invalid`, `not_applicable` (an empty assertion collection),
or `unavailable` when validation cannot run. Issues contain only closed codes,
optional numeric assertion/parent indexes and allowlisted field identifiers.
Rejected values, arbitrary field names, report prose and exception messages are
never echoed. The same parser serves completed-report ingestion.

Assertion keys are `subject`, `predicate`, `object`, `value`, `text`, `parents`.
Subject, predicate and text are strings. Parents are exact full assertion IDs,
not source locators, prefixes or prose. Narrative classifications such as STATIC
belong in authored text; per-assertion `status`, `origin` or `verification` fields
are not accepted. Origin and verification are server-assigned attributed inference
and unverified status.

Existing narrative forms remain supported: plain text, supported JSON summaries,
answers, findings, observations and sourced facts. Existing extraction caps are
40 assertions, 40 parents per assertion and 8192 text characters. Assertion/text
extraction truncation is explicit in feedback; excessive parent count is invalid.

Format readiness establishes neither completed-producer provenance nor current
parent eligibility, source visibility or final ingestion. Invalid reports remain
available as originally authored. Submit a separately named corrected report;
the supervisor chooses whether and when to complete the role. Optional Knowledge
ingestion failure does not reverse otherwise authorized AL completion. Final
publication still enforces existing completed producer, latest output, role,
graph revision, source and scope guards.

The prior invalid pilot report and all historical failures remain evidence.
A subsequent native demonstration requires a new scoped AL task/invocation;
these interfaces do not permit replacement-provenance or lifecycle bypasses.

## Direct AL dispatch references

Direct AL writer handoffs now prepare advisory context on both LIGHT and full
routes. Planning, design and recovery dispatches also refresh their references.
Standalone AL has no authenticated Knowledge principal and explicitly labels this
as a bounded raw-source fallback; it never substitutes operator or database authority.
Authenticated Harness agents continue receiving the scoped project graph through
`await_assignment`, using their registered role, task/stage, affected entities and
budget. The current native worker instruction requires that tool call after enrollment
and refresh after source, scope or recovery changes. The server-prepared return
contains cited structured graph evidence and exact presentation/receipt linkage;
that observation alone does not demonstrate model use.
The assembler selects the current task and amendments, the admitted plan where
appropriate, scoped files, manifest consumers/checks and applicable guidance.
Recovery references identify actual recorded failed ledger entries, with a warning
to inspect currentness before acting. Missing sources, changed rules, unavailable
manifests and exhausted budgets remain explicit. Context never grants authority.

Items retain the `reference`, `revision`, `purpose` contract, limited to 16 items
and 8192 canonical JSON bytes. A smaller requested byte budget is enforced.
Metadata records role, stage, scope, task revision, source hashes and snapshot ID.
Identical applicable guidance is presented once with every selected path and scope;
it is omitted as a whole if that provenance cannot fit. File references are hashes
of bounded regular files; directories and unavailable files are named as gaps.
No semantic requirement/interface/consumer relationship is inferred from filenames.

Fresh, comparison and LIGHT reviewer packets receive a pure reference projection
of their already constructed packet fields. Only comparison projection includes
its admitted fresh report and comparison inputs. Projection performs no filesystem,
run-state or Knowledge corpus reads. `packet_basis_sha256` hashes the packet before
its `knowledge` and `knowledge_metadata` additions. Field references carry their
own canonical content hashes. This restricted view does not qualify clean native
reviewer provenance; the existing corpus retrieval refusal stays enforced.

Writer handoff receipts contain the context snapshot alongside the immutable prompt.
Automatic dispatch additionally retains exact prepared prompt bytes and their hash.
These are preparation observations. Transport delivery, returned authored work and
independently demonstrated use require their own observations. Existing mixed
public/held-out evaluations and unavailable native metrics remain unchanged; direct
reference assembly does not establish relevance acceptance or close issue #57.

Typed query candidate admission now scores only the authorized lexical matches
before applying the 2000-candidate cap. Exact entity/source entry points retain
their existing priority. It uses no global cross-project relevance statistics.
Final typed ordering uses word-boundary cosine overlap, preserving whole identifiers
and snake_case/camelCase components. This limits scattered matches in long excerpts
and avoids counting `wait` inside `await`. Explainable source-role preferences keep
implementation evidence, test-focused objectives and relevant recorded decisions
distinct. Recorded approval never grants execution authority. Untyped legacy query
candidate ordering is retained. These remain lexical heuristics, separate from
semantic candidate fusion and independently assessed answer quality.

Delta review projection refers to the issued `delta` field and keeps only compact
packet-basis, preparation and provenance-gap metadata. Requirements, evidence and
comparison inputs remain in the issued packet itself. Reference items are not
repeated in metadata; existing delta packet budgets remain enforced.

The supervised independent frozen evaluation on the same public index reported
three supported cases, one partial case and two misses across six questions.
Predefined source-path hits were 4/8 after the change versus 1/8 before; the earlier
single expected file cited the wrong symbol. All 106 after-change and 96 before-change
citation hashes verified. Six queries totaled 21.55 seconds versus 12.91 seconds,
and 194051 versus 193430 serialized bytes. This is improved source relevance with
remaining misses and slower retrieval, not overall acceptance or demonstrated
provider use. No quality tuning followed disclosure of these results.
