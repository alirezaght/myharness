"""Challenge the delivered tests by moving a Python mapping update past its lock."""

import ast
import re
import shutil
import tempfile
from pathlib import Path


def validate(spec):
    rule = spec["lock_scope"]
    if (
        not isinstance(rule, dict)
        or set(rule) != {"source", "post", "mapping", "lock"}
        or not all(isinstance(v, str) for v in rule.values())
        or rule["source"] not in spec["sources"]
        or not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.py", rule["source"])
        or not rule["mapping"].isidentifier()
        or not rule["lock"].isidentifier()
        or not rule["post"].startswith("/")
        or not isinstance(spec.get("delivered_pytest"), str)
        or not re.fullmatch(r"[\w-]+(?:/[\w-]+)*", spec["delivered_pytest"])
    ):
        raise ValueError("invalid Python lock_scope contract")


def variants(source, rule):
    tree = ast.parse(source)
    handlers = [
        f
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef)
        and any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and d.func.attr == "post"
            and d.args
            and isinstance(d.args[0], ast.Constant)
            and d.args[0].value == rule["post"]
            for d in f.decorator_list
        )
    ]
    if len(handlers) != 1:
        return
    handler = handlers[0]

    def writes(stmt):
        for n in ast.walk(stmt):
            if (
                isinstance(n, ast.Subscript)
                and isinstance(n.ctx, ast.Store)
                and isinstance(n.value, ast.Name)
                and n.value.id == rule["mapping"]
            ):
                return True
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == rule["mapping"]
                and n.func.attr == "update"
            ):
                return True
        return False

    sections = [
        n
        for n in handler.body
        if isinstance(n, ast.With)
        and len(n.items) == 1
        and isinstance(n.items[0].context_expr, ast.Name)
        and n.items[0].context_expr.id == rule["lock"]
        and any(map(writes, n.body))
    ]
    if len(sections) != 1:
        return
    section = sections[0]
    if any(writes(stmt) for stmt in handler.body if stmt is not section):
        return
    idx = handler.body.index(section)
    original = list(section.body)
    stores = [i for i, stmt in enumerate(original) if writes(stmt)]
    for name, start in (
        ("after_acquire", 0),
        ("before_writes", stores[0]),
        ("before_last_write", stores[-1]),
    ):
        tail = original[start:]
        section.body = original[:start] or [ast.Pass()]
        handler.body[idx + 1 : idx + 1] = tail
        yield name, ast.unparse(tree)
        del handler.body[idx + 1 : idx + 1 + len(tail)]


def check(frozen, candidate, spec, image, before_case, expected_passes):
    from native_pytest_gate import _run_container

    rule = spec["lock_scope"]
    baseline = spec["delivered_pytest"]
    results = {"candidate": candidate, "rule": rule, "variants": {}}
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "candidate"
        shutil.copytree(frozen, copy)
        path = copy / rule["source"]
        source = path.read_text()
        mutants = list(variants(source, rule))
        if not mutants:
            return dict(results, status="unsupported lock or mapping update shape")
        for name, mutant in mutants:
            if before_case:
                before_case()
            path.write_text(mutant)
            result = _run_container(copy, copy / baseline, None, image, witness=True)
            results["variants"][name] = {
                "exit": result["exit"],
                "assertions": result["assertion_failures"],
            }
        witnesses = {node for v in results["variants"].values() for node in v["assertions"]}
        path.write_text(ast.unparse(ast.parse(source)))
        if before_case:
            before_case()
        control = _run_container(
            copy,
            copy / baseline,
            {
                "important_requirements": {"lock scope": sorted(witnesses)},
                "expected_passes": expected_passes,
            },
            image,
        )
        if control["verdict"] != "PASS":
            return dict(results, status="normalized control did not pass")
        observed = set(control.get("passed_checks", []))
        for variant in results["variants"].values():
            variant["assertions"] = sorted(observed.intersection(variant["assertions"]))
        results["control_checks"] = sorted(observed)
    return dict(results, status="tested")


def passed(result, candidate, spec):
    if (
        not isinstance(result, dict)
        or result.get("candidate") != candidate
        or (result.get("rule") != spec["lock_scope"])
    ):
        return False
    checks = result.get("control_checks")
    if result.get("status") != "tested" or not isinstance(checks, list) or not checks:
        return False
    variants = result.get("variants")
    return (
        isinstance(variants, dict)
        and set(variants) == {"after_acquire", "before_writes", "before_last_write"}
        and all(
            isinstance(v, dict)
            and type(v.get("exit")) is int
            and v["exit"] == 1
            and isinstance(v.get("assertions"), list)
            and v["assertions"]
            and all(isinstance(node, str) and node in checks for node in v["assertions"])
            for v in variants.values()
        )
    )
