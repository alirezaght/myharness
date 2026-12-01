# Milestone 3 shadow gate trial

A shared HTTP contract grades three components in a synthetic Python service. The producer returns inventory, the summary consumes the producer’s response, and health is independent. The operator assigns component roots to each scenario. The shadow runner reads base and candidate Git blobs, follows Python imports in both revisions, and proposes gates. Every trial runs all three HTTP checks in separate isolated containers. The full contract determines reference failures, including any the proposed gates missed.

| Frozen change | Selected gates | Failing reference gates | Missed | Audit wall time | Time spent in omitted gates | Container starts that selection would omit |
|---|---|---|---:|---:|---:|---:|
| Local health edit | Health | None | 0 | 0.983 s | 0.582 s | 2 |
| Producer renames a response field | Stock, total | Stock, total | 0 | 0.956 s | 0.286 s | 1 |
| Unknown dynamic import | All three | None | 0 | 0.984 s | 0 s | 0 |
| Incorrect operator mapping and faulty summary | Health | Total | 1 | 0.988 s | 0.574 s | 2 |

Times are medians of three trials per variant on a local Docker host with the image already built. The planner took 0.101–0.109 s across the four medians. Omitted-gate time is measured inside the executed reference and estimates what a future selected run could avoid. It includes repeated container provisioning. It does not measure a selected-only wall time or savings over direct coding. The deliberately incorrect mapping would have produced a false green in every trial. Keep selection in shadow mode. [Raw receipts](results.jsonl)

Run from the repository root with Docker available.

```sh
docker build -t myharness-m1-verifier benchmarks/native_verifier
image_id=$(docker image inspect -f '{{.Id}}' myharness-m1-verifier)
python3 benchmarks/native_shadow/prove.py --image "$image_id" --trials 3
```

The packaged entry point is `scripts/native_shadow.py` under the plugin root. Both hosts use it. It compares pinned commits, ignores unrelated working-copy edits and needs an operator-owned contract outside the repository. This pilot supports Python modules with conventional import paths and explicit scenario mappings. Unsupported analysis widens selection. Include service resources and configuration in the trusted source list. An unmaterialized changed input prevents a passing coverage claim. The contract binds only the declared service and scenarios. Whole-repository CI, production performance and provider token usage require their own measurements.

## Provider contracts across components

Both hosts can run the packaged `native_provider_plan.py` with `--repo`, full `--base` and `--candidate` commit IDs, and `--catalogue` pointing to an operator-owned JSON file outside the candidate repository. The catalogue declares the Pact directory, component directory prefixes, provider checks and expected downstream provider identities for every component. See the [STANDARD catalogue](../native_rollout/standard-providers.json).

The planner reads ordinary Pact blobs from both Git trees and follows consumer-to-provider relationships, including removed edges. Missing expected Pacts, unregistered provider checks, malformed contracts and unmapped changes widen the prediction to the entire registered reference. These cases report unverified coverage. The STANDARD runner always executes the registered reference, records its outcome separately, and compares actual failures with the prediction. The operator must supply the complete reference for a wider coverage claim.
