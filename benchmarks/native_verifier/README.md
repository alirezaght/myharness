# Native writer milestone 1

Use the packaged `native-work` skill from an authorized Codex or Claude Code conversation. The external runner keeps its verifier, contract and receipts outside the candidate checkout. For this fixture the operator builds an image, resolves its local content ID and runs the same command after each checkpoint.

```sh
docker build -t myharness-m1-verifier benchmarks/native_verifier
image_id=$(docker image inspect -f '{{.Id}}' myharness-m1-verifier)
python3 plugins/myharness/scripts/native_verify.py --workspace "$candidate" \
  --contract benchmarks/native_verifier/contract.json --image "$image_id"
```

The candidate contains `service.py` from this directory and the `inventory` package from `benchmarks/al_speed/reference`. The external verifier starts a fresh, network-isolated service for each scenario. It snapshots the declared source files and runs expectations outside the candidate process. Checkpoints apply to those files only. The operator must select all service dependencies and supply a trusted Python image. A PASS receipt grants no deployment authority.

The December 1 trial exercised one live Codex session through a test-writing turn and a repair turn. The runner explicitly passed its failing receipt to the resumed session. Both turns used GPT-6.2 Sol at medium effort. The two faults were present before the first edit. A duplicate Flask endpoint initially prevented startup and was corrected before behavioral grading. The guest case uses synthetic listings. Claude Code requested Opus at medium effort and returned a weekly-limit error before inference. The provider trial used explicit task prompts. Plugin skill discovery is covered separately by package tests.

[Receipts and usage](results.json) include four controls. For each control, the source of each fixture module came from either the saved faulty checkout or the repaired checkout. The four [delivered tests](delivered-tests.py.txt) ran unchanged in a separate container. To repeat with saved checkout paths, place the delivered tests in the repaired checkout as `test_service.py` and run

```sh
python3 benchmarks/native_verifier/prove.py --faulty "$faulty" --repaired "$repaired" --image "$image_id"
```

The per-turn times cover provider CLI invocations. They exclude fixture setup, external verification, and time between turns. The trial measures defect detection. A paired benchmark against direct usage remains under issue #223.
