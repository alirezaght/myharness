"""Every `al_<module>.<name>` a host's scripts use exists in that host's own module (#204).

Some scripts are shared byte-for-byte between the Claude and Codex hosts while modules they import
differ per host (the model policy, for one). A shared script that calls a name only one host
defines passes that host's tests and crashes on the other at run time: `al step` called
`al_models.spawn_args`, which only the Codex policy defines, and failed at its first Claude dispatch."""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOSTS = [ROOT / host / "skills/al/scripts" for host in ("claude", "codex")]


def defined(module):
    names = set()
    for node in ast.parse(module.read_text()).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names |= {(alias.asname or alias.name).split(".")[0] for alias in node.names}
    return names


def unresolved(scripts):
    """(file, line, reference) for each `al_x.name` whose module in `scripts` lacks `name`."""
    cache, missing = {}, []
    for path in sorted(scripts.glob("al_*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id.startswith("al_")):
                continue
            module = scripts / (node.value.id + ".py")
            if not module.exists():
                continue
            if module not in cache:
                cache[module] = defined(module)
            if node.attr not in cache[module]:
                missing.append((path.name, node.lineno, node.value.id + "." + node.attr))
    return missing


@pytest.mark.parametrize("scripts", HOSTS, ids=lambda p: p.parts[-4])
def test_every_module_reference_resolves_within_its_own_host(scripts):
    assert unresolved(scripts) == []


def test_a_name_defined_only_on_the_other_host_is_reported(tmp_path):
    (tmp_path / "al_models.py").write_text("def resolve(st, role):\n    return {}\n")
    (tmp_path / "al_step.py").write_text("import al_models\n\n\ndef agent(st):\n"
                                         "    return al_models.spawn_args(al_models.resolve(st, 'x'))\n")
    assert unresolved(tmp_path) == [("al_step.py", 5, "al_models.spawn_args")]
