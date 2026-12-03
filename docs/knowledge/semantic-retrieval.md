# Semantic retrieval operator guide

Semantic retrieval is an optional local CPU feature in the existing Knowledge query path. It adds semantic candidates to the existing lexical and typed-graph context pipeline; it does not replace that pipeline or make similarity a fact, permission, dependency, or approval. No remote embedding service is called. Without a usable model, query falls back to graph retrieval and keeps citations available.

## Configure the optional model

The default installation has no model runtime dependency. Use Python 3.13 or newer, install the optional extra, and provision the two files below into a directory you control. The model comes from the public Hugging Face repository `sentence-transformers/all-MiniLM-L6-v2`, pinned to revision [`1110a243fdf4706b3f48f1d95db1a4f5529b4d41`](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41). This revision and the expected SHA-256 values are the runtime's verified manifest: Harness checks the bytes itself before opening the ONNX model and tokenizer. The runtime does not read a user-supplied manifest file.

```sh
uv sync --locked --extra semantic
mkdir -p "$HOME/.local/share/harness/models/all-MiniLM-L6-v2"
model_dir="$HOME/.local/share/harness/models/all-MiniLM-L6-v2"
revision=1110a243fdf4706b3f48f1d95db1a4f5529b4d41
curl -fL "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/$revision/onnx/model.onnx" -o "$model_dir/model.onnx"
curl -fL "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/$revision/tokenizer.json" -o "$model_dir/tokenizer.json"
shasum -a 256 "$model_dir/model.onnx" "$model_dir/tokenizer.json"
```

The expected hashes, in command order, are:

```text
6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452  model.onnx
be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037  tokenizer.json
```

Set the model directory in the same environment as Harness. This is a local path, not a model name or URL:

```sh
export HARNESS_KNOWLEDGE_MODEL="$HOME/.local/share/harness/models/all-MiniLM-L6-v2"
```

The model runtime uses ONNX Runtime's CPU provider, one inference thread, 384-dimensional embeddings, masked-mean pooling, and tokenizer truncation at 256 tokens. Provisioning is explicit; Harness does not download model files. If you do not want semantic indexing or inference, leave `HARNESS_KNOWLEDGE_MODEL` unset. If the optional packages or model files are missing, malformed, or fail validation, semantic candidates are unavailable and the ordinary graph path remains available.

## Opt in and query

Knowledge indexing is opt-in. The task must already exist and have an investigated repository. For a task `<id>`:

```sh
uv run harness knowledge inspect <id>
uv run harness knowledge refresh <id>
uv run harness knowledge inspect <id>
uv run harness knowledge query <id> "where is retry state persisted?"
```

Refresh incrementally updates that task's authorized repository snapshot. Review `status`, `latest_refresh`, `snapshot_coverage` and any coverage gaps in `inspect`; `incomplete`, `deferred`, `unsupported` or stale coverage means retrieval is partial. Use `--include PATH` on refresh only when you intentionally want to restrict the indexed paths. Existing `HARNESS_KNOWLEDGE=off|auto|on` behavior still applies to investigation-time refresh; it does not provision the model.

The CLI currently exposes no `--mode` flag. Its query request uses `auto`: when `HARNESS_KNOWLEDGE_MODEL` is set and valid, this requests **hybrid** retrieval; otherwise it uses the graph path. The response's `retrieval` object reports `requested_mode`, `effective_mode`, `availability`, `partial`, `cache_hits`, `inferred_chunks`, `model_calls`, `inferred_bytes`, `indexed_vector_bytes`, `remote_cost_usd` and `local_compute_cost_usd`. `remote_cost_usd` is zero because inference is local; `local_compute_cost_usd` is deliberately unmeasured (`null`).

Callers using the Python query API can request `retrieval_mode="semantic"` for semantic candidates alone or `retrieval_mode="hybrid"` to fuse them with lexical candidates, then pass the request to `harness.knowledge.query.query`. The CLI's `auto` mode is the supported operator route for hybrid retrieval. Exact identifiers, entity resolution and typed graph expansion remain part of the shared context construction; semantic-only candidate selection does not turn similarity into a relationship.

Each query response includes a `bundle_hash`, `snapshot_id`, `retrieval` diagnostics, assertions, and citation objects. Citations identify a repository locator, source version/content hash, byte span and span hash. Treat the cited source as the evidence: a retrieved file hit or semantic-association label is not proof that the returned span supports a claim. Use `harness knowledge explain <id> <bundle-hash> <assertion-id>` to inspect an assertion's citations and source authority. Re-run `inspect` when results are empty, stale or partial; empty results do not prove absence.

To check the command surface installed in your environment:

```sh
uv run harness knowledge query --help
uv run harness knowledge refresh --help
```

## Offline behavior

The default graph route works without semantic packages, model files or network access. With `HARNESS_KNOWLEDGE_MODEL` unset, a query follows the graph path and returns its ordinary citations; the `retrieval` diagnostic may be omitted because semantic retrieval was not requested. To deliberately exercise and observe the unavailable-model fallback, point the setting to a path that does not exist and query the same indexed task:

```sh
HARNESS_KNOWLEDGE_MODEL="$HOME/.cache/harness/model-that-is-not-installed" \
  uv run harness knowledge query <id> "where is retry state persisted?"
```

The response's `retrieval` object should report `effective_mode: "graph"` and an unavailable reason, while retaining ordinary citations. The semantic adapter does not attempt to download a replacement. A fallback response is usable but has no semantic candidate coverage. Do not compare it as though it had run semantic retrieval.

## Access, freshness and resource bounds

Authorization and snapshot partitioning precede semantic ranking and source embedding. Only currently eligible source versions enter candidate selection; secret-like source text and sensitive query text are not embedded. Project and task visibility, source grants, purges and current citation checks continue to apply. A citation that no longer validates is excluded. Refresh after source changes; stale or incomplete coverage is reported rather than silently treated as current. Embeddings are reused only when source version, model identity and chunker identity match. Changed or removed source versions no longer contribute current vectors, and retention/purge removes associated cache state.

Semantic work is intentionally bounded per query: at most 6 source versions and 96 chunks are examined. Chunks are at most 4 KiB each. Each model call accepts at most 16 inputs of at most 8192 UTF-8 bytes; text is truncated to 256 tokens. The per-project semantic cache is capped at 8,192 vectors or 16 MiB of vector bytes, whichever limit is reached first. At 384 float32 values each, a vector occupies 1,536 bytes before SQLite row and database overhead. These bounds can yield partial semantic coverage; inspect the `partial` diagnostic.

## Recorded implementation choice and evaluation

The implementation uses an explicitly provisioned, hash-pinned `all-MiniLM-L6-v2` ONNX model with the existing scoped SQLite store. This avoids transferring repository content to a remote embedding provider and avoids adding a vector service. The trade-offs are local CPU time, optional runtime dependencies, roughly 90 MB of ONNX model storage, vector-cache growth and a fixed English sentence model. The actual Harness workflow record is issue [#61](https://github.com/alirezaght/myharness/issues/61), task `t-f07a4849`, question `Q27`, proposal `1`, “Optional local ONNX sentence embeddings with scoped SQLite vectors.” The recommendation is recorded as **pending**, response `null`; it has not been accepted and is not operator approval or rollout authorization. The read-only workflow export and checksum are reproduced in the audit appendix below.

The held-out comparison used six fixed questions over a frozen public source slice from upstream revision [`c26e4c5a8b06ab782c2b6381299e9bbef358fc8b`](https://github.com/alirezaght/myharness/tree/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b), with corpus revision `4c3cb4845a857012dd575992d7edcc9ffbf3ba2a`. Source labels and expected answer components were independently reviewed; full and partial support were judged from cited spans. These are scenario results for this six-question slice, not a population estimate:

| Retrieval arm | Expected files hit | Full-span support | Partial-span support | Verified citations | Median query time | Sum query time | Six-query model calls | Native bundle bytes |
| --- | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| Lexical | 3 / 8 | case 2 | cases 3, 6 | 96 | 0.118 s | 0.721 s | 0 | 193,987 |
| Graph | 3 / 8 | case 2 | cases 3, 6 | 96 | 0.287 s | 1.732 s | 0 | 194,197 |
| Semantic | 7 / 8 | cases 1, 2, 3, 5, 6 | case 4 | 82 | 0.278 s | 1.655 s | 6 | 186,854 |
| Hybrid | 6 / 8 | cases 1, 2, 3, 6 | case 4 | 85 | 0.408 s | 2.508 s | 6 | 193,295 |

Expected-file hits measure whether an expected file appeared, not whether the answer was present in the returned span. The source review found no full support for case 4 in either embedding arm; hybrid also did not fully support case 5. The citation totals count verified citation records, not precision. The reported query timings are six measured runs, not a performance guarantee. A separate warm-up recorded 28 queries, 26.87 seconds, 1,227 vectors, 1,884,672 logical vector bytes and 83 marked source versions. It is one fixture, not typical index-cost guidance. Remote model charges were zero; local electricity, hardware cost and dollar savings were not measured.

### Actual AL planning use and separate delivery fixture

An actual AL Architect planning packet/report for an unrelated scratch-retention question records partial semantic retrieval receipt `07a2f928a7aac8cb2dd6f7e9a3116964` from snapshot `604e4b5aa6e89fc6f4f9f98a9e20717f`. Its bounded report excerpt says the retrieval was “explicitly partial and semantically selected.” The report SHA-256 is `33605fdb4d645b6605d5a86ef10ccb4a88c6b5902dc1310e3c38c9eb241d9dee`; its binding identifies AL session `p45-61-use-semantic`, planning occurrence `0`, and report run ID `9175b55d`. The SHA-256 of the bound packet is `69e5897a3703a1e9496c05ec9af00a4558d10fcdae6700528479195b82e52bcc`; its source observation is `86137f1381e5a7a2be67b28718b8d4bc18a1e73b37683f8cf62a629178d83943`. Relative evidence paths and the packet/task/source bindings are listed below. The captured run record still says `RUNNING` in `PLANNING`; this proves an authored planning report used an issued partial packet, not a completed or approved run. The report records additional reads from `docs/storage-lifecycle.md` and the storage-lifecycle and verification-preflight tests. It is not evidence that similarity alone established the scratch-retention conclusion or that cleanup occurred.

Separately, the delivery fixture exercised a Harness `OperationController` assignment with fixture-generated native session registration. Its live receipt is `8d63022fe74165bf21732c589b0e5ed1`; the observation reports hybrid mode, two local model calls and citations. Its offline receipt is `dd0c2b75d122b89940debac9a6e1fe4c`; that observation reports graph fallback with citations. The log prints `LIVE hybrid available True` and `OFFLINE graph model-unavailable`. The fixture test explicitly says it did **not** observe native model use by an AL planner. Neither observation proves unseen model context or discretionary actions.

## Audit appendix: cases, spans, identities and artifact bytes

The values above are derived from the 24 immutable arm outputs and source-span review pinned in `61-acceptance-artifacts.json`. The complete public-source slice is revision `c26e4c5a8b06ab782c2b6381299e9bbef358fc8b`; each source link below is a permalink at that revision. The original slice manifest also binds corpus revision `4c3cb4845a857012dd575992d7edcc9ffbf3ba2a` and source-file SHA-256 values. One deterministic distractor, `al/verification-tiers.json`, was included for case 1. The six cases are fixed; the label file records independent source judgments.

| Case | Held-out question | Expected public source path(s) | Reviewed answer component(s) |
| ---: | --- | --- | --- |
| 1 | When may a successful managed scratch allocation be deleted, and what does an empty process group establish? | [`docs/storage-lifecycle.md`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/docs/storage-lifecycle.md) | Owner and relevant descendants settled; reaped leader and empty group prove group completion only. |
| 2 | What does test_missing_dependency_refuses assert when uv.lock or pyproject.toml is absent? | [`al/codex/skills/al/tests/test_remote_github.py`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/al/codex/skills/al/tests/test_remote_github.py) | Applicability UNRESOLVED. Mocked refusal semantics. |
| 3 | Does ‘consumers’ mean only importers, or can it include callers of an HTTP endpoint? | [`harness/knowledge/consumers.py`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/harness/knowledge/consumers.py)<br>[`README.md`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/README.md) | Includes HTTP callers where authorized active snapshot AL facts establish them; absence is inconclusive. |
| 4 | How should tests start from an already-admitted implementation run without rebuilding it for each test? | [`al/codex/skills/al/tests/run_templates.py`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/al/codex/skills/al/tests/run_templates.py) | run_state("implemented") restores a private byte-identical copy. |
| 5 | Which command and flags does AL recommend for verifying a change, and how do I list the selected tests? | [`al/README.md`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/al/README.md) | uv run python al/verify_changed.py; --list; --tier all; no serial host runs. |
| 6 | How does Harness knowledge connect consumer queries to AL code facts, and what must be true before it can return them? | [`README.md`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/README.md)<br>[`harness/knowledge/consumers.py`](https://github.com/alirezaght/myharness/blob/c26e4c5a8b06ab782c2b6381299e9bbef358fc8b/harness/knowledge/consumers.py) | Opt-in, protected shared analyser, authorized active snapshot; al-facts-unavailable and not-indexed are explicit limitations. |


Span support is graded from the expected source file's citation bytes: `full` means every listed component appeared in a current cited span, `partial` means at least one but not all appeared, and `absent` means none appeared. The grader rechecks both full-source and returned-span SHA-256. These grades are not answer-quality, precision or population estimates.

| Case | Expected source span components inspected | Lexical | Graph | Semantic | Hybrid |
| ---: | --- | --- | --- | --- | --- |
| 1 | `storage-lifecycle.md`: owner and all relevant descendants<br>`storage-lifecycle.md`: group completion only<br>`storage-lifecycle.md`: immutable evidence has been published | absent | absent | full | full |
| 2 | `test_remote_github.py`: def test_missing_dependency_refuses<br>`test_remote_github.py`: assert inventory(repo)['obligations'][0]['applicability']=='UNRESOLVED' | full | full | full | full |
| 3 | `consumers.py`: Static importers and runtime (HTTP endpoint) callers<br>`consumers.py`: scope may see in its active snapshot<br>`consumers.py`: rather than guessing edges | partial | partial | full | full |
| 4 | `run_templates.py`: run_state("implemented")<br>`run_templates.py`: restores a fresh, private copy<br>`run_templates.py`: byte-identical | absent | absent | partial | partial |
| 5 | `al/README.md`: uv run python al/verify_changed.py <br>`al/README.md`: --list<br>`al/README.md`: --tier all | absent | absent | full | absent |
| 6 | `consumers.py`: must be opted in<br>`consumers.py`: through `alctl run`<br>`consumers.py`: scope may see in its active snapshot<br>`consumers.py`: al-facts-unavailable<br>`consumers.py`: not-indexed | partial | partial | full | full |


Each cell above corresponds to one raw output file named `<case>-<arm>.json`. This table exposes every per-question receipt ID; every receipt in the four arms used snapshot `ff43dedfb653ffeda82fd6df3f041071`. Artifact SHA-256 values are listed in the following byte ledger.

| Case | Lexical receipt | Graph receipt | Semantic receipt | Hybrid receipt |
| ---: | --- | --- | --- | --- |
| 1 | `786877f7a1598290f5d9d0ba689f73b0` | `4c81ee0e266da5bc664903c665157e7d` | `d80d34c6de0d9050e3b31b282a098b07` | `169598a9032489686ce104f92481e0ff` |
| 2 | `1f54dfed6a1d0461635f36424ec16473` | `7df20af3912b71de0fd4c5762a8adea7` | `a596000dd24ea6160f2f5692c4b85342` | `c2a10e3f67439e8ba9f1c8ee0c6a7aa9` |
| 3 | `35ecc8987334a902309906c68b78e3a0` | `7b42a57ebe2057880cffea239e6702a7` | `bbe67bb39d522a5cc4850b2a2f982d85` | `1122ae20e682574f55d3f289b7141159` |
| 4 | `764f03ae457bb8a491ef63352805066c` | `3c7ace26a740178b2bfb868729b42537` | `0b8a65cf2afbd2a5608d21db2acb8f18` | `6549e0a0b6cef60dc8f204eb9f74a871` |
| 5 | `f5207f3cd6114ff650beb0f55317d14a` | `4db14bc2ebc4eda17df5f0f07440c9b7` | `9e04a8e752e53c6141505bc9b91415db` | `dfa82c0fc9216286749528570c318633` |
| 6 | `ed45a5ae3856351340f299d495678259` | `39c3077f55c6bd658c1706bfedb2fa04` | `e3e14ffa4f3627c675e4d59585e3cabf` | `2ac75991779e1ef0d71032243bf8012e` |


#### Workflow proposal record

The read-only workflow export `61-decision-workflow-source.json` has SHA-256 `2e74bc9dee57d5929ac6c82f3bb48c18ecca75546e1fa39763c77318dda8f39f`. Its relevant row is reproduced here so readers can distinguish an implementation choice from a human decision:

```json
{
  "task_id": "t-f07a4849",
  "question_id": 27,
  "id": 1,
  "title": "Optional local ONNX sentence embeddings with scoped SQLite vectors",
  "recommendation": "Use an explicitly provisioned, hash-pinned all-MiniLM-L6-v2 CPU ONNX model and the existing scoped SQLite store. Keep lexical and typed-graph retrieval available when the local provider is unavailable.",
  "status": "pending",
  "response": null
}
```

The separately pinned checklist (`61-decision-checklist.json`, SHA-256 `d58b8059201bf07afca34ee91230f8ae3f95dc6e6d2ec0795859d827e36461a4`) records zero decided and 27 unresolved items. No approval is implied.

#### AL report binding and bounded source excerpts

The planner report `61-semantic-use-report.json` is pinned by SHA-256 `33605fdb4d645b6605d5a86ef10ccb4a88c6b5902dc1310e3c38c9eb241d9dee`. Its identity is bound across this report, its saved planning packet and AL runtime record:

| Field | Recorded value |
| --- | --- |
| AL session / planning occurrence | `p45-61-use-semantic` / `0` |
| AL run ID / attempt ID | `9175b55d` / `cde91bc47b7f3dbdf9d16d9c` |
| Packet SHA-256 | `69e5897a3703a1e9496c05ec9af00a4558d10fcdae6700528479195b82e52bcc` |
| Source-observation SHA-256 | `86137f1381e5a7a2be67b28718b8d4bc18a1e73b37683f8cf62a629178d83943` |
| Task package SHA-256 | `c50181c013edc7e74b40a3ab0270177ff55e77ea455c99358396b55494e893cc` |
| Target source revision | `4c3cb4845a857012dd575992d7edcc9ffbf3ba2a` |
| Relative packet record | `semantic-evaluation-slice/.codex/al-runtime/p45-61-use-semantic/step/planning-cde91bc47b7f3dbdf9d16d9c.json` |
| Relative runtime record | `semantic-evaluation-slice/.codex/al-runtime/p45-61-use-semantic.json` |

A second bounded excerpt from the report states: “retain a successful managed scratch allocation when the only settlement evidence is an empty process group and a reaped leader.” It cites public `docs/storage-lifecycle.md` assertion `494ca78cfd22a7a464d743027773be1a648890bfe9d0e230715eccadbfeb3dfe` (source SHA-256 `4e9f0413f72a0a7646295b0b7320cb5b1a39cdc9c2d7700b07547e605c70806b`) and test assertions `a920a55d1fab282a24c1d16a99209db54f1fd8fe7167ad590e19868820062c27` and `c810de8e274fe058889dcc4c0973c36096e984fb5d0856ed9702b91eb3ae4fdb`. The full source documents are linked at the public source revision above. The report states that no source bytes or tests were changed or executed during that planning analysis; it does not claim an operational cleanup action.

#### Artifact byte ledger

`61-acceptance-artifacts.json` has SHA-256 `5ab1cdcfeaa1ed67cf66f6dec59a5bba087379a5b79e393c2b264799e2378433`; that immutable manifest pins all files below, including all 24 raw arm responses, their measurement program, held-out labels, source grading, separate delivery observation/log/test and actual AL report. Paths are relative to the evidence bundle root. The workflow export is pinned separately above.

| Evidence bundle path | SHA-256 |
| --- | --- |
| `61-decision-checklist.json` | `d58b8059201bf07afca34ee91230f8ae3f95dc6e6d2ec0795859d827e36461a4` |
| `61-final-span-review.json` | `dc0af764a1e853be890c3d4d091bd035d13a261de30bf07800704838a13f1bb4` |
| `61-public-delivery-observation.json` | `4c97ffe5cb3ed0fa3c6ad1e7ade1319a6be61de4680fbc9b48cb43b37b401306` |
| `61-public-delivery-observation.log` | `9df389ca9b7587eb5e308a5831f25c8386da2045a804425c97ad9a9aacabb62b` |
| `61-semantic-use-report.json` | `33605fdb4d645b6605d5a86ef10ccb4a88c6b5902dc1310e3c38c9eb241d9dee` |
| `four-arm-semantic-frozen2/1-graph.json` | `0bcc53433af0a91ee2823dbecb1753f9aa4da6167e082915d50124b3aee0da5b` |
| `four-arm-semantic-frozen2/1-hybrid.json` | `e0ed593dfc838313a78e166de546784e5d9a248f611b04c7a659efd2b0dafb71` |
| `four-arm-semantic-frozen2/1-lexical.json` | `d7f750296267a8a5d20a4a126f9981d41037b1943bb070146c57f72c18c6a565` |
| `four-arm-semantic-frozen2/1-semantic.json` | `d59462c90d4b7b01e89ad1c3f62c8fc156f64224648079cb6fa0390152c486c0` |
| `four-arm-semantic-frozen2/2-graph.json` | `ce70c937eec1ad6476ab7789bfbde1061c6ec72e556b634b17d8d548232a49ba` |
| `four-arm-semantic-frozen2/2-hybrid.json` | `d6e2579d35916df0012d345addbd46a0091ab3ce57566ca3326b461375163f60` |
| `four-arm-semantic-frozen2/2-lexical.json` | `abdb544505d6a6724883c31e648c1564b5188a446889b03723d9b113cacb1b4a` |
| `four-arm-semantic-frozen2/2-semantic.json` | `0f260d53620f2470d3723b86c17ed7b9b630dae93f04dfbb093d159de59cca7c` |
| `four-arm-semantic-frozen2/3-graph.json` | `230c519337ec498236675814a8b9bd0b1885fe967afcd2a7c42f6ca0459a2b6b` |
| `four-arm-semantic-frozen2/3-hybrid.json` | `a149efc053b1bc56b1b6c33e1765949aff592acbe5472bbc45da629636a0628e` |
| `four-arm-semantic-frozen2/3-lexical.json` | `4082beec72a6f220470f8f451ad046af11ce24366fd9add76b6d69b2074b1404` |
| `four-arm-semantic-frozen2/3-semantic.json` | `fa1a49d2b99f0c55b90e4bbb7398075971dcb64c43d81b8e68c5e54eaf22697a` |
| `four-arm-semantic-frozen2/4-graph.json` | `1d42971b1b631f40137e15cc3913eea8ddbefd10512f4f77c83dc62fb1559f3c` |
| `four-arm-semantic-frozen2/4-hybrid.json` | `703c37d7e43b9768d9c2d62084b88095e89d98624948bcafa1c072cc68d2e260` |
| `four-arm-semantic-frozen2/4-lexical.json` | `ae6c1a5008e4bdc9b3cb820818e2a4b6462c0d2861943f89051c2ef53babb565` |
| `four-arm-semantic-frozen2/4-semantic.json` | `92c557efe15f8e71eb25cbbda22d7f041e9b5072d1e97ecb3533bfecc6a9425c` |
| `four-arm-semantic-frozen2/5-graph.json` | `d3bedd22a4b0ac6373f3f72926983616cedf6de0ddf8d85cd4f9256e52322828` |
| `four-arm-semantic-frozen2/5-hybrid.json` | `7b703e430e5325c483fcfae35e21b56b87d84f6de62b2fc55f46a657e14430b7` |
| `four-arm-semantic-frozen2/5-lexical.json` | `7e7170e4e003f0b3456c025c16f248d8a03922eac0d2ac9354418f47face3d08` |
| `four-arm-semantic-frozen2/5-semantic.json` | `48baa5898c02bfbf3d5bc1e319c129143d3075c1271b08c72a7a3736c2184453` |
| `four-arm-semantic-frozen2/6-graph.json` | `91c14981972a0d9ecfb641395756ac22d11e975da3234671d94a95524ec95138` |
| `four-arm-semantic-frozen2/6-hybrid.json` | `44692766362d75d22ca5ad1249592886c676d0dfa9783a892ecf561a5310ce9b` |
| `four-arm-semantic-frozen2/6-lexical.json` | `96cdd4c0cc0cf94f1c2461807302e884c2202b7ba26d0386b873dd88f4139daf` |
| `four-arm-semantic-frozen2/6-semantic.json` | `c499c395f0997b8a17dfaaa9bbedaad9856e683e8035cb1e020d0ba1ed8535a9` |
| `four-arm-semantic-frozen2/results.json` | `fa8e21fbac3a8c7273cff9d5fa5042c9137d80bc3e1d1d6be72623dcee2f25ce` |
| `four-arm-semantic-frozen2/warmup.json` | `67564008e3530553ba6df398bd1efb82f3126db12a5df23d13c50add3006772f` |
| `four_arm_trial.py` | `86ae12dcf996a3094faf4ccdce8cbc11e015c4a3f97077d79aeceb7105662797` |
| `grade_semantic_spans.py` | `7e4cf14f9b427d582c916dba3d657d7e844175aeb726228816ab731c37a9b930` |
| `heldout-source-labels.json` | `37f601c94ab4a0d9f33dd838125a87fe7ab55aa047ffd3cc091b8beede205973` |
| `semantic-delivery-lab/tests/test_operator_semantic_delivery.py` | `09e5d47b3596095bf40b3fa6dff92561c0cfc5ca6c82677776e360465b6a6624` |
| `semantic-evaluation-engine-final/manifest.json` | `f6e9911406070f37e0727e619c8f8029189abb36394e40c5ded8543a7d3383dc` |
| `semantic-evaluation-slice-manifest.json` | `89c14915df7ff1a00cd531fdb5f538c3f965c8fe46021cd51a41b5fba4339656` |


The delivery artifacts are deliberately distinct from the AL planning report: `61-public-delivery-observation.json` records a fixture-authenticated assignment (`4c97ffe5cb3ed0fa3c6ad1e7ade1319a6be61de4680fbc9b48cb43b37b401306`), and its log (`9df389ca9b7587eb5e308a5831f25c8386da2045a804425c97ad9a9aacabb62b`) records live hybrid and offline graph outputs. The corresponding fixture test is `semantic-delivery-lab/tests/test_operator_semantic_delivery.py` (SHA-256 `09e5d47b3596095bf40b3fa6dff92561c0cfc5ca6c82677776e360465b6a6624`). The independent AL report hash and its packet/run bindings appear above.

#### Public audit bundle and verification

The [published audit bundle](semantic-retrieval-audit/README.md) contains the portable [verifier](semantic-retrieval-audit/verify.py), [corruption checks](semantic-retrieval-audit/check_artifacts.py), [recorded summary](semantic-retrieval-audit/recorded-summary.json), [proposal export](semantic-retrieval-audit/proposal.json), [AL report extract](semantic-retrieval-audit/al-use-report.json), [issued retrieval extract](semantic-retrieval-audit/al-issued-evidence.json), [packet binding](semantic-retrieval-audit/al-packet.json), [runtime capture](semantic-retrieval-audit/al-capture.json), raw published arm outputs under [four-arm-semantic-frozen2](semantic-retrieval-audit/four-arm-semantic-frozen2/), held-out source labels, span review, and the [derivation and byte manifest](semantic-retrieval-audit/manifest.json). These are repository files available to any reader; the audit does not require the private evidence bundle or an external, unshipped verifier.

From the repository root, run the verifier with Python 3 and Git:

```sh
python3 docs/knowledge/semantic-retrieval-audit/verify.py --repository .
```

It reads the companion directory and checks public file hashes, joins between the published AL records, and all 86 source-file hashes against public Git revision `c26e4c5a8b06ab782c2b6381299e9bbef358fc8b`. The pinned Git object must already be present in the checkout; the verifier does not fetch it. For disposable positive and corruption cases, run:

```sh
python3 docs/knowledge/semantic-retrieval-audit/check_artifacts.py .
```

That command creates isolated copies and an independent Git object store from the checkout, then checks successful audit and expected rejection for missing or altered evidence. It does not modify the published inputs. See the [companion instructions](semantic-retrieval-audit/README.md) for what each check proves and its limits.

The publication manifest distinguishes byte-identical public files from extracts and withheld originals. The audit can rehash byte-identical records and validate retained extract fields against each other and public source bytes. It cannot independently rehash omitted original bytes, authenticate private acquisition, recover withheld raw trial outputs/logs or establish the provenance of the publisher's original timing and native response-size measurements. The original timings and response byte counts remain recorded measurements; the verifier sums the published values, but does not rerun inference, reproduce original serialization lengths, benchmark hardware or establish compute savings. It is an audit of a fixed published record, not a fresh experiment or approval of the still-pending proposal.
