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

The paired planning records disclose the number of additional source files their authors
named, not independently instrumented tool-call or source-read counts. Their input artifact
byte counts measure the supplied planning packets, not total context or model tokenization.
Generation cost is unavailable (`null`); the recorded latency is one native generation, not a
controlled latency comparison. The operator trial and paired plans are bounded to one public
decision fixture and one task prompt. These observations do not establish general usefulness,
runtime quality, or cost-effectiveness across repositories.
