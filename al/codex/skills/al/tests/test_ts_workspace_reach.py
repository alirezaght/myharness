from types import SimpleNamespace
import json

from al_ts_workspace import reverse_reach


def snapshot(importers, deps):
    paths = ["packages/ui", "apps/web", "apps/other"]
    lock = ['lockfileVersion: "9.0"', 'importers:']
    for path, groups in importers.items():
        lock.append(f"  {path}:" + (" {}" if not groups else ""))
        for group, dependencies in groups.items():
            lock.append(f"    {group}:")
            for name, metadata in dependencies.items():
                lock.append(f"      '{name}':")
                lock.extend(f"        {key}: '{value}'" for key, value in metadata.items())
    files = {
        "pnpm-workspace.yaml": b"packages: [packages/*, apps/*]",
        "pnpm-lock.yaml": "\n".join(lock).encode(),
        "package.json": b'{"name":"root"}',
    }
    for path in paths:
        files[path + "/package.json"] = json.dumps({
            "name": "@app/" + path.split("/")[-1],
            "dependencies": deps.get(path, {}),
        }).encode()
        files[path + "/src/index.ts"] = b"export const value = 2;"
    return files


def test_reach_keeps_removed_base_link_and_literal_external_consumer():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    current = snapshot(importers, {})
    importers["apps/web"] = {"dependencies": {"@app/ui": {"version": "link:../../packages/ui", "specifier": "workspace:*"}}}
    base = snapshot(importers, {"apps/web": {"@app/ui": "workspace:*"}})
    changed = "packages/ui/src/index.ts"
    current["services/probe/tools/probe.py"] = b'open("packages/ui/src/index.ts")'
    scan = SimpleNamespace(files=current, base=base, paths=[changed])
    def references(_, tokens):
        if changed in tokens:
            return {changed: ["services/probe/tools/probe.py"]}
        assert b"@app/ui" in tokens["packages/ui"]
        return {}
    assert reverse_reach(scan, references, {"services/probe"}) == (
        {changed}, {"services/probe", "packages/ui", "apps/web"}, {"services/probe/tools/probe.py"}
    )


def test_missing_workspace_link_retains_conservative_fallback():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {"apps/web": {"@app/ui": "workspace:*"}})
    scan = SimpleNamespace(files=files, base=files, paths=["packages/ui/src/index.ts"])
    assert reverse_reach(scan, lambda *_: {}) == (set(), set(), set())

def test_typescript_alias_and_relative_import_reach_undeclared_consumers():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    files["tsconfig.base.json"] = b'{"compilerOptions":{"paths":{"@shared/*":["packages/ui/src/*"]}}}'
    files["apps/web/tsconfig.json"] = b'{"extends":"../../tsconfig.base.json"}'
    files["apps/other/src/index.ts"] = b'import { value } from "../../../packages/ui/src/index";'
    changed = "packages/ui/src/index.ts"
    scan = SimpleNamespace(files=files, base=files, paths=[changed])
    assert reverse_reach(scan, lambda *_: {}) == ({changed}, {".", "packages/ui", "apps/other", "apps/web"}, set())

def test_relative_imports_keep_consumers_through_root_index_and_sibling_modules():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    files["scripts/bridge/index.ts"] = b'import { value } from "./helper";'
    files["scripts/bridge/helper.ts"] = b'import { value } from "../../packages/ui/src/index";'
    files["apps/web/src/index.ts"] = b'import { value } from "../../../scripts/bridge";'
    changed = "packages/ui/src/index.ts"
    scan = SimpleNamespace(files=files, base=files, paths=[changed])
    assert reverse_reach(scan, lambda *_: {}) == ({changed}, {".", "packages/ui", "apps/web"}, set())


def test_runbook_globs_and_exact_loads_still_count_without_sibling_references():
    from al_python_imports import TokenFinder, _reference_tokens

    finder = TokenFinder(_reference_tokens("docs/runbooks/assistant-connector.md"))
    assert finder.present(b'glob("docs/runbooks/*.md")')
    assert finder.present(b'Path("docs/runbooks").iterdir()')
    assert finder.present(b'open("docs/runbooks/assistant-connector.md")')
    assert not finder.present(b'open("docs/runbooks/another-service.md")')


def test_bare_import_base_url_and_non_js_directory_loader_preserve_reach():
    from al_python_imports import TokenFinder

    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    files["apps/other/tsconfig.json"] = b'{"compilerOptions":{"baseUrl":"../../packages"}}'
    changed, loader = "packages/ui/src/index.ts", "services/probe/loader.py"
    files[loader] = b'Path("packages/ui/src").glob("*.ts")'
    scan = SimpleNamespace(files=files, base=files, paths=[changed])

    def references(_, tokens):
        return {target: [loader] if TokenFinder(values).present(files[loader]) else []
                for target, values in tokens.items()}

    assert reverse_reach(scan, references, {"services/probe"}) == (
        {changed}, {"packages/ui", "apps/other", "services/probe"}, {loader}
    )


def test_absolute_alias_target_falls_back_to_conservative_scope():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    files["apps/other/tsconfig.json"] = b'{"compilerOptions":{"baseUrl":"/outside/repo"}}'
    changed = "packages/ui/src/index.ts"
    scan = SimpleNamespace(files=files, base=files, paths=[changed])
    assert reverse_reach(scan, lambda *_: {}) == (set(), set(), set())


def test_virtual_root_dirs_include_consumers_of_merged_typescript_tree():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    files["apps/other/tsconfig.json"] = b'{"compilerOptions":{"rootDirs":["src","../../packages/ui/src"]}}'
    changed = "packages/ui/src/index.ts"
    scan = SimpleNamespace(files=files, base=files, paths=[changed])
    assert reverse_reach(scan, lambda *_: {}) == ({changed}, {"packages/ui", "apps/other"}, set())

def test_ci_fixture_text_is_not_a_python_typescript_directory_read():
    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    changed, fixture = "packages/ui/src/index.ts", "ci/test_config.py"
    files[fixture] = b'EXPECTED = """\nchanges:\n  - packages/ui/**/*\n"""'
    scan = SimpleNamespace(files=files, base=files, paths=[changed])
    assert reverse_reach(scan, lambda _, tokens: {changed: [fixture]} if changed in tokens else {}) == (
        {changed}, {"packages/ui"}, set()
    )


def test_python_composed_literal_directory_glob_keeps_its_service():
    from al_python_imports import TokenFinder

    importers = {path: {} for path in (".", "packages/ui", "apps/web", "apps/other")}
    files = snapshot(importers, {})
    changed, loader = "packages/ui/src/index.ts", "services/probe/loader.py"
    files[loader] = b'list((Path("packages") / "ui" / "src").glob("*.ts"))'
    scan = SimpleNamespace(files=files, base=files, paths=[changed])

    def references(_, tokens):
        return {target: [loader] if TokenFinder(values).present(files[loader]) else []
                for target, values in tokens.items()}

    assert reverse_reach(scan, references, {"services/probe"}) == (
        {changed}, {"packages/ui", "services/probe"}, {loader}
    )
