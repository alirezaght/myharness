"""External grading for the inventory build task. The arms never see these checks.

- acceptance: the hidden API tests and the transfer maintenance tests, against the delivered code.
- wire: eight raw-request probes past the JSON decoder and conversion limits; each must return its
  specified status with the error shape and leave every item unchanged.
- lock_scope: the delivered tests must fail when the transfer's locked section is cut short at each
  of three boundaries (they guard the atomicity the spec requires).
"""

import json
import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
WIRE = """
from inventory import create_app
import json, sys
c = create_app().test_client()
for name in ['a', 'b']:
    assert c.post('/items', json=dict(name=name, quantity=20, price='1.00')).status_code == 201
snapshot = c.get('/items').get_json()
out = []
for case in json.load(sys.stdin):
    res = c.post('/transfers', data=case['raw_json'], content_type='application/json')
    obj = res.get_json(silent=True)
    out.append(dict(status=res.status_code, expected=case['status'],
                    error_shape=isinstance(obj, dict) and set(obj) == {'error'}
                    and isinstance(obj['error'], str) and bool(obj['error']),
                    unchanged=c.get('/items').get_json() == snapshot))
print(json.dumps(out))
"""


def grade(tree, task, oracle):
    image = task["image"]
    contract = json.loads(
        (REPO / "benchmarks/native_rollout/inventory-light-wire-contract.json").read_bytes()
    )
    result = {}
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        for rel in (
            "benchmarks/al_speed/hidden/test_hidden_acceptance.py",
            "benchmarks/al_speed/maintenance/test_transfers.py",
        ):
            shutil.copy(REPO / rel, hidden)
        run = oracle.pytest_in_container(tree, hidden, image)
        result["acceptance"] = dict(
            exit=run["exit"], passed=len(run["passed"]), failed=run["assertion_failures"]
        )
    cases = [
        c
        for c in contract["scenarios"]["valid_missing_id_past_decoder_limit"]
        if c["path"] == "/transfers"
    ]
    cases += [
        contract["scenarios"][n][2]
        for n in ("oversized_quantity", "deeply_nested_quantity", "out_of_range_decimal_exponent")
    ]
    try:
        probes = json.loads(oracle.python_in_container(tree, WIRE, json.dumps(cases), image))
    except (RuntimeError, ValueError) as exc:
        probes = [dict(error=str(exc)[:500])] * len(cases)
    ok = [
        p.get("status") == p.get("expected") and p.get("error_shape") and p.get("unchanged")
        for p in probes
    ]
    result["wire"] = dict(passed=sum(map(bool, ok)), of=len(cases), probes=probes)
    source = tree / contract["lock_scope"]["source"]
    rule = contract["lock_scope"]
    mutants = (
        list(
            oracle.lock_scope_mutants(
                source.read_text(), rule["post"], rule["mapping"], rule["lock"]
            )
        )
        if source.exists()
        else []
    )
    if mutants:
        kills = oracle.mutant_kills(tree, task["delivered_tests"], rule["source"], mutants, image)
        result["lock_scope"] = dict(
            killed=sum(m["killed"] for m in kills["mutants"].values()), of=3, **kills
        )
    else:
        result["lock_scope"] = dict(
            killed=0, of=3, status="no single locked section holds the writes"
        )
    result["score"] = dict(
        acceptance=result["acceptance"]["exit"] == 0,
        wire=result["wire"]["passed"],
        lock_scope=result["lock_scope"]["killed"],
    )
    return result
