# Engineering paths: first SSE slice

The shared AL analyser and Knowledge snapshot now describe the dashboard failure
SSE path. This is a bounded static slice, not complete event infrastructure discovery.
The real producer is `DashboardHandler._frame` in `harness/dashboard/server.py`;
`STREAM_PATH`, the route branch and `_stream` bind it to `/api/stream`.
`connect` in `harness/dashboard/static/app.js` constructs an `EventSource` and
registers a literal `failure` listener. The shared event entity is
`event:sse:/api/stream#failure`. The identical event name on another endpoint
has a different identity. No runtime delivery or payload compatibility is inferred.

Each relation retains source bytes, a whole-source hash, observed revision/blob
identity and static verification status through existing refresh/query/explain.
Refresh replaces changed/deleted routing assertions in current snapshots and retains
old assertions and snapshots. Query limits remain 40 assertions, 2 hops per path,
200 examined edges and 32768 bytes. Seed several connected entities to investigate
a chain longer than two edges.

## Explicit applicability

Ordinary mentions of decisions remain references. A dedicated Markdown declaration
can record applicability without changing approved decisions:

```engineering-links
{"schema":1,"links":[{"subject":"event:sse:/api/stream#failure","relation":"relevant-test","target":"symbol:tests.test_dashboard_stream:test_read_failure_is_one_frame_and_recovers","support":"test_read_failure_is_one_frame_and_recovers asserts one failure frame and subsequent recovery in the SSE stream; source relevance only, not a passing execution claim."},{"subject":"event:sse:/api/stream#failure","relation":"relevant-test","target":"symbol:tests.test_dashboard_busy:test_dashboard_view_reports_busy_db_as_retryable_wait","support":"test_dashboard_view_reports_busy_db_as_retryable_wait calls _frame and asserts the failure event and busy payload; relevance only, not a passing execution claim."},{"subject":"event:sse:/api/stream#failure","relation":"governed-by","target":"decision:DEC-0010","support":"DEC-0010 Decision specifies server-pushed live updates; Rationale cites docs/SPEC.md section 8.11."},{"subject":"event:sse:/api/stream#failure","relation":"governed-by","target":"decision:DEC-0017","support":"DEC-0017 Decision says failures are shown in the dashboard; its Rationale cites docs/SPEC.md section 12."},{"subject":"file:harness/dashboard/server.py","relation":"implements","target":"file:docs/SPEC.md","support":"SPEC section 8.11 requires live status updates without manual page refreshes. This declaration identifies the dashboard implementation, not independently established entailment."}]}
```

Only `governed-by`, `implements` and `relevant-test` can be declared. References
are exact scoped entity strings, not name-similarity matches. These declarations
are **unverified attributed inferences**. External-target resolution remains
explicitly unresolved; a declaration is never proof that its target exists or
that its applicability follows from an approved decision. Read the referenced
source through the existing query/explanation route. Malformed declarations
report a gap. No `verified-by` declaration is accepted.

Tests importing an implementation gain `relevant-test` links. This establishes
source relevance, not behavioral coverage, assertion quality or a passing run.
Execution-backed coverage requires separately bound valid execution evidence.

## Public acceptance rerun

The operator demonstration is checked without mutating its retained state:

```sh
python3 scripts/knowledge_evaluation/engineering_path_acceptance.py --artifacts /path/to/public-artifacts
```

The artifact directory should contain `58-engineering-lifecycle/` (including
staged-deletion outputs), `58-operator-pilot4/`, `58-manual-independent.txt`, `60-D1-result.json`, and
the matching `explorer60/` checkout with its protected AL planning admission.
The verifier opens the lifecycle SQLite database read-only, checks receipt,
bundle and snapshot identities, verifies bundle hashes and captured citation
whole/span hashes, and uses `git show HEAD:<locator>` for citations observed at
an immutable Git revision. Explicit working-tree citations are checked against
captured bytes and remain labeled as working-tree evidence. If a changed
working-tree source is absent or only a truncated excerpt survives, the
verifier reports that citation as unavailable instead of treating its source
hash as independently checked. It checks the
changed route and the uncommitted deletion (withheld as incomplete), then the
separate staged-deletion refresh (published without the deleted consumer). It
also binds the actual Architect report to its protected session, run, attempt,
scope, issued packet and Git snapshot. The verifier never starts AL, performs
refresh, or writes to fixtures.

For a later rerun, capture the same public operator lifecycle outputs (initial,
changed-before-refresh, old and new event query, deleted consumer, and
post-delete refresh), its SQLite state and matching installed fixture. Retain
the actual AL report alongside the corresponding protected admission and
planning checkout. Do not substitute generic receipts for a planning report or
interpret source relevance as executed test coverage. Compare with manual source
inspection for evidence correctness and investigation effort; one demonstrated
path does not establish full project value, speedups, dynamic resolution or
runtime delivery.

## Supported static subset and gaps

Python analysis follows direct same-class `self.method` calls and literal or unique
module-constant path equality branches invoking a handler. Literal returned encoded
SSE frames join only when exactly one configured route reaches their method.
JavaScript analysis tokenizes strings/comments, accepts a uniquely declared
`EventSource` receiver and literal or unique constant absolute path, and accepts
literal listener names on direct bare local receivers. Member, computed, optional,
wrapped and delegated listener expressions remain unresolved; a property suffix
never borrows a same-named local binding. Embedded JSX/component languages and
markup contexts require a language parser and remain unresolved in this subset.
The dashboard's query-only helper is recognized by a
bounded conditional return whose appended values begin with `?` or are empty.
Reassignment, receiver shadowing, computed paths/events and ambiguous producer
routes remain unresolved. Dynamic `with` bodies (including nested closures and ambiguous contextual
methods) cannot establish constructor, constant, helper or receiver identity. Braced
bodies are bounded exactly; unbraced forms conservatively retain uncertainty
through the enclosing lexical scope. Unaffected lexical scopes remain usable.
When an SSE source references bare JavaScript `eval`, the analyser reports an
unresolved binding. Evaluated code can replace a receiver or its listener, including
from a nested function. Capability `engineering-sse-v6` and extractor
`6+al-code-facts-6` supersede earlier provider assertions even for unchanged bytes;
older provider responses cannot cache their engineering edges under this version.
Historical assertions and snapshots remain retained. Static call edges do not establish dynamic dispatch.

This syntax subset does not establish cloud Pub/Sub subscriptions, arbitrary
framework routing, event schemas, runtime endpoint ownership or causal delivery.
Current tests use the shared source analyser and disposable repositories/SQLite;
installed-launcher acceptance, browser visual inspection and observed AL planning
use are distinct evidence obligations.
