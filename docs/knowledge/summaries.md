# Knowledge summaries

Knowledge summaries are optional explanations over a bounded, authorized snapshot. They are
shown in the Knowledge panel after an operator asks for one, and can also appear in a
task context bundle when every supporting assertion is already part of that bundle. A summary
does not replace the graph, source records, approved architecture, or task requirements.

## Dashboard use

Open the task's **Knowledge** panel, index eligible sources if needed, enter a component,
project, or task subject, select the summary scope, and choose **Generate explanation**.
Each claim displays its type (fact, inference, assumption, disagreement, or unknown) and topic.
Expand a cited assertion to revalidate access and inspect the source locator, byte span, hash,
and excerpt. The summary also shows its snapshot freshness, source-review status, uncertainty,
coverage limits, and authority notice. A generated explanation remains unreviewed until an
independent human source review is recorded.

Saved explanations are revalidated when the Knowledge status is read. A changed, missing,
superseded, or newly inaccessible source is shown as stale or unavailable; expand the evidence
and use the raw Knowledge search to inspect what remains accessible. Historical explanations
retain their original snapshot identity and are labeled historical when their evidence remains
authorized. They are not silently rewritten to describe the current graph.

If the provider, evidence, budget, or storage limit prevents generation, the panel states that
the explanation is unavailable and renders the bounded raw observation bundle returned by the
same request. Raw source search remains available independently of summary generation. Provider
and source text are treated as untrusted evidence, and no explanation grants execution or
approval authority.

## Evaluation evidence

`summary_use_acceptance.py --artifacts ARTIFACTS_DIR` performs a read-only deterministic check of the
public claim-level review, the summary and raw planning reports, the native trial result, the
protected planning receipts, and the cited source bytes. The artifacts directory must contain
the supplied `62-*.json` files and the public fixture's relative
`58-operator-pilot4/install/repo` tree with its protected `.codex/al-runtime` receipts. The
check validates report and source identities, citation assertion IDs, claim categories and
the cited source spans; it does not treat an overall PASS string as evidence.

The original author-disclosed additional source names are retained separately from the host
observations. `62-observed-planning.json` exports the exact original trials' public data-read
receipts. The oracle binds each arm to its protected attempt and revision, reconstructs the
cat/numbered/search/range outputs from source bytes, and recomputes commands, file accesses,
distinct files and confirmed emitted bytes. These counts exclude protocol packets, instructions,
listings and Git status; they do not measure physical filesystem IO or unobserved reasoning.
Host planning duration includes scheduling and model time.

`62-paired-retrieval.json` retains six alternating raw/summary pairs on disposable copies of the
same captured database, with every serialized result retained and hashed. The oracle verifies
that database identity, source/assertion/citation and summary identities, payload hashes and
sizes, pair order, positive timings and recalculated medians agree. Raw retrieval starts with a
question and issues a receipt; saved-summary retrieval uses its known identifier and revalidates
dependencies. Copying, connection setup, one-time generation and model planning are excluded;
filesystem caches and concurrent host load are uncontrolled. This is a scoped operation
comparison, not evidence that every summary-enabled assignment is faster.

Planning packet byte counts are not total context or model tokenization. Generation cost remains
unavailable (`null`), separately from native token usage. The operator trial and paired plans are
bounded to one public decision fixture and one task prompt. These observations do not establish
general usefulness, runtime quality, or cost-effectiveness across repositories.
