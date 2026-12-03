# Portable semantic retrieval audit

From the repository root, with Python 3 and Git available:

```sh
python3 docs/knowledge/semantic-retrieval-audit/verify.py --repository .
```

This read-only audit needs the public Git object
`c26e4c5a8b06ab782c2b6381299e9bbef358fc8b` in the checkout. A shallow clone
that lacks it fails with a missing pinned Git source diagnostic. Obtain public
repository history through your normal Git acquisition process before an offline
audit. The command itself never downloads anything. It needs no model, SQLite
database, credentials, native session storage, Harness installation or environment.
The script also works from another directory when `--repository` identifies the
checkout. It resolves companion inputs beside itself.

The audit recomputes 24 case/arm results across six held-out questions, 359 citation
spans, file hits and ranks, exact phrase support grades, aggregate recorded query
times, model-call counts, native response sizes, and 28 warm-up observations. It
hashes 86 sources read through `git show` at the pinned public revision. The corpus
identity `4c3cb4845a857012dd575992d7edcc9ffbf3ba2a` identifies the original selected
corpus, not an additional source-tree dependency. File hits do not prove answer
support; exact phrase misses can have equivalent support elsewhere. These six cases
do not establish population relevance or general performance.

[manifest.json](manifest.json) is the publication ledger. `public_files` gives
SHA-256 hashes of the obtainable JSON bytes. Each `original_inputs` entry describes
an original input, its original hash, its disposition, and a mapping from original
JSON pointers (`from`) to published pointers (`to`). Empty pointers mean the entire
JSON value. For extracts, all fields outside retained pointers are omitted; array
order is retained. Explicit transformations describe further removals or text
redaction. The original 37 acceptance inputs all have dispositions; added proposal,
issued retrieval and bounded runtime observations are separately identified.
`summary_derivation` records the acceptance fields copied to
[recorded-summary.json](recorded-summary.json).

Byte-identical inputs can be rehashed against both ledger hashes. Extracts have
new publication hashes. Their original hashes identify retained private evidence;
a public reader cannot independently rehash withheld original bytes or authenticate
the original acquisition by inspecting this bundle. The ledger is an integrity
record within the checkout, not a signature from an external authority. The
publisher compared retained fields against originals before publication. No original
failure is cleared by this publication.

The original native response byte lengths and timings remain **recorded measurements**.
The audit sums them; it does not rerun inference, reproduce original serialization
lengths from smaller extracts, benchmark hardware, price local compute or establish
savings. The final warm-up database size is a recorded observation, not rebuilt.
Raw acquisition scripts, engine inventory, fixture source and execution log are
withheld and have explicit ledger dispositions. Private source trees, databases,
credentials, native logs, machine paths and unrelated runtime state are excluded.

[al-use-report.json](al-use-report.json) preserves the actual explanatory report
text with one installed-path replacement, its hashes and bounded bindings.
[al-packet.json](al-packet.json) and [al-capture.json](al-capture.json) expose the
shared packet/task/observation/attempt/session/run bindings and captured
`RUNNING` / `PLANNING` state. [al-issued-evidence.json](al-issued-evidence.json)
preserves the cited partial retrieval receipt, snapshot and public citation spans.
The audit checks internal joins and public source bytes. This is authored partial
planning evidence, not proof of completed AL execution, approval, invisible model
context or discretionary actions. Portable `private-al/` names in the ledger are
logical source labels, not acquisition paths.

[61-public-delivery-observation.json](61-public-delivery-observation.json) records
the separate fixture-authenticated delivery observation: live hybrid retrieval and
unavailable-model graph fallback. It does not show observed native model use.
[proposal.json](proposal.json) remains proposal 1 for task `t-f07a4849`, question 27,
`pending` with null response. **No rollout or human approval is recorded.**

Run disposable positive and negative checks with:

```sh
python3 docs/knowledge/semantic-retrieval-audit/check_artifacts.py .
```

These checks copy only the publication, create an independent public Git object
store without alternates, clear task environment variables and use an empty HOME.
They verify normal and optimized Python operation, then require specific nonzero
failures for a missing input, changed citation span, missing case/arm, inconsistent
AL binding, changed public hash, and missing pinned revision. Semantic mutations
also update the file's publication hash so deeper checks must catch them. Each
invocation hashes its inputs and Git store before and after to prove read-only
behavior. The independent object-store check is distinct from a clean committed
candidate-checkout proof, which is recorded separately during delivery verification.
