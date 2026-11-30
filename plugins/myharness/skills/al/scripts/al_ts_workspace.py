"""Reverse reach of TypeScript source in a literal pnpm workspace."""

import ast
from collections import defaultdict
import json
import posixpath
import re

from al_repository_facts import PathScope


MODULES = (".ts", ".tsx")
DEPENDENCIES = ("dependencies", "devDependencies", "optionalDependencies")


def _workspace(files):
    from al_package_checks import _pnpm_metadata
    from al_repo_python import expand_members

    lock = _pnpm_metadata(files["pnpm-lock.yaml"].decode())
    workspace = _pnpm_metadata(files["pnpm-workspace.yaml"].decode())
    if str(lock.get("lockfileVersion")) not in {"9", "9.0"} or lock.get("settings", {}).get("excludeLinksFromLockfile"):
        raise ValueError("unqualified pnpm lock")
    patterns = workspace["packages"]
    if not isinstance(patterns, list):
        raise ValueError("nonliteral workspace")
    members = {"."}
    for pattern in patterns:
        if not isinstance(pattern, str) or pattern.startswith(("!", "/", ".")):
            raise ValueError("unsupported workspace pattern")
        paths = expand_members(pattern, files) if "*" in pattern else [pattern]
        members.update(p for p in paths if p + "/package.json" in files)
    importers = lock["importers"]
    if set(importers) != members:
        raise ValueError("workspace importer set differs from authored members")
    manifests = {p: json.loads(files["package.json" if p == "." else p + "/package.json"]) for p in members}
    names = {m["name"]: p for p, m in manifests.items() if isinstance(m.get("name"), str)}
    if len(names) != sum(isinstance(m.get("name"), str) for m in manifests.values()):
        raise ValueError("ambiguous workspace package name")

    reverse = defaultdict(set)
    for consumer, manifest in manifests.items():
        importer = importers[consumer]
        for group in DEPENDENCIES:
            locked = importer.get(group, {})
            declared = manifest.get(group, {})
            for name in set(locked) | set(declared):
                entry = locked.get(name, {})
                version = entry.get("version", "")
                specifier = declared.get(name, "")
                if not isinstance(version, str) or not isinstance(specifier, str):
                    raise ValueError("unsupported pnpm dependency")
                if version.startswith("link:"):
                    target = posixpath.normpath(posixpath.join(consumer, version.removeprefix("link:")))
                    if (target not in members or name not in declared
                            or entry.get("specifier") != specifier
                            or name in names and names[name] != target):
                        raise ValueError("local dependency does not match the current workspace declaration")
                    reverse[target].add(consumer)
                elif name in names or specifier.startswith(("workspace:", "file:", "link:")) or version.startswith("file:"):
                    raise ValueError("local dependency missing a workspace lock link")
        for peer in manifest.get("peerDependencies", {}):
            if peer in names:
                reverse[names[peer]].add(consumer)
    return members, reverse, names


CONFIG = re.compile(r"(?:tsconfig|jsconfig)(?:\.[\w-]+)?\.json")


def _add_alias_edges(files, vertex, reverse, members):
    from al_code_facts import parse_jsonc

    configs = {path: parse_jsonc(files[path].decode()) for path in files
               if CONFIG.fullmatch(posixpath.basename(path))}

    def declared_paths(path, seen=()):
        if path in seen or len(seen) > 16:
            raise ValueError("cyclic TypeScript configuration")
        data = configs[path]
        parents = data.get("extends", [])
        if isinstance(parents, str):
            parents = [parents]
        for parent in parents:
            if parent.startswith("."):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), parent))
                target = target if target.endswith(".json") else target + ".json"
                if target not in configs:
                    configs[target] = parse_jsonc(files[target].decode())
                yield from declared_paths(target, (*seen, path))
        options = data.get("compilerOptions", {})
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), options.get("baseUrl", ".")))
        # baseUrl supplies bare specifiers. rootDirs merges directories for
        # relative imports and typeRoots can consume declarations directly.
        directories = [base] if "baseUrl" in options else []
        for field in ("rootDirs", "typeRoots"):
            raw = options.get(field, [])
            if not isinstance(raw, list):
                raise ValueError("nonliteral TypeScript resolution directory list")
            directories.extend(posixpath.normpath(posixpath.join(posixpath.dirname(path), item))
                               for item in raw)
        for directory in directories:
            yield directory
            yield from (member for member in members if member != "." and
                        (directory == "." or member.startswith(directory + "/")))
        for replacements in options.get("paths", {}).values():
            if not isinstance(replacements, list):
                raise ValueError("unsupported TypeScript paths")
            for replacement in replacements:
                prefix = replacement.split("*", 1)[0]
                yield posixpath.normpath(posixpath.join(base, prefix))
        for reference in data.get("references", []):
            yield posixpath.normpath(posixpath.join(posixpath.dirname(path), reference["path"]))

    for path in tuple(configs):
        for target in declared_paths(path):
            reverse[vertex(target)].add(vertex(path))
    return set(configs)


def _add_relative_edges(files, vertex, reverse):
    from al_blob_analysis import SCRIPT_EXTENSIONS, script_edges

    paths = [path for path in files if path.endswith(SCRIPT_EXTENSIONS)]
    values = files.content_items(paths) if hasattr(files, "content_items") else ((p, files[p]) for p in paths)
    for path, data in values:
        origin = vertex(path)
        if origin.startswith(":") and origin.endswith("/index"):
            reverse[origin].add(posixpath.dirname(origin))
        if b"./" not in data:
            continue
        for kind, target, *_ in script_edges(path, data.decode(errors="replace")):
            if kind == "imports" and target.startswith("path:"):
                reverse[vertex(target.removeprefix("path:"))].add(origin)


def _literal_python_path(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left, right = _literal_python_path(node.left), _literal_python_path(node.right)
        if left is not None and right is not None:
            return posixpath.join(left, right) if isinstance(node.op, ast.Div) else left + right
    if isinstance(node, ast.Call) and node.args and not node.keywords:
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name in {"Path", "PurePath", "PurePosixPath", "join", "joinpath"}:
            values = [_literal_python_path(arg) for arg in node.args]
            if isinstance(node.func, ast.Attribute) and name == "joinpath":
                values.insert(0, _literal_python_path(node.func.value))
            if all(value is not None for value in values):
                return posixpath.join(*values)
    return None


def reverse_reach(scan, references, units=()):
    """Return qualified changed modules and affected workspace paths.

    Union the base and candidate ledgers. Missing source ownership, unresolved
    local dependency declarations and changes to resolution inputs retain the
    caller's existing conservative fallback.
    """
    scope = PathScope(scan.paths)
    changed = {p for files in (scan.files, scan.base) for p in files if scope.covers(p)}
    modules = {p for p in changed if p.endswith(MODULES)}
    if not modules or any(not p.endswith(MODULES + (".md", ".mdx", ".markdown")) for p in changed):
        return set(), set(), set()
    affected = set()
    reached_python = set()
    try:
        for files in (scan.base, scan.files):
            members, reverse, names = _workspace(files)
            owners = sorted((members | set(units)) - {"."}, key=lambda p: (-p.count("/"), p))
            owners_set = set(owners)
            def owner(path):
                if posixpath.isabs(path) or path == ".." or path.startswith("../"):
                    raise ValueError("TypeScript resolution leaves the captured repository")
                while path not in owners_set and path not in {"", "."}:
                    parent = posixpath.dirname(path)
                    if parent == path:
                        raise ValueError("unresolvable TypeScript resolution path")
                    path = parent
                return path or "."
            roots = {owner(path) for path in modules if path in files}
            if not roots <= members - {"."}:
                return set(), set(), set()

            def vertex(path):
                unit = owner(path)
                if unit != ".":
                    return unit
                # A root helper is a file, not a dependency on the whole
                # root package. Retain its own reverse importers.
                if path.endswith(MODULES + (".js", ".jsx", ".mjs", ".cjs")):
                    path = posixpath.splitext(path)[0]
                return ":" + path

            # Preserve literal cross-package source references, including references
            # from Python and scripts to a workspace that also exports TS.
            configs = _add_alias_edges(files, vertex, reverse, members | set(units))
            _add_relative_edges(files, vertex, reverse)
            tokens = {unit: [unit.encode() + b"/"] for unit in members - {"."}}
            for name, unit in names.items():
                if unit in tokens:
                    tokens[unit].append(name.encode())
            from al_blob_analysis import SCRIPT_EXTENSIONS
            for target, sources in references(scan, tokens).items():
                reverse[target].update(vertex(path) for path in sources if path.endswith(SCRIPT_EXTENSIONS))
            # Non-JS code may load source files as data. Bind that reach to
            # the changed file rather than to mentions of other exports.
            file_tokens = {}
            file_literals = {}
            directory_globs = {}
            for path in modules:
                literals = {path, posixpath.basename(path)}
                globs = set()
                directory = posixpath.dirname(path)
                while directory and directory != "." and owner(directory) == owner(path):
                    literals.update((directory, directory + "/"))
                    globs.update(directory + "/" + glob for glob in ("*", "?", "["))
                    directory = posixpath.dirname(directory)
                file_literals[path], directory_globs[path] = literals, tuple(globs)
                file_tokens[path] = [path.encode(), posixpath.basename(path).encode()]
                file_tokens[path].extend(quote + literal.encode() + quote
                                         for quote in (b'"', b"'") for literal in literals)
                file_tokens[path].extend(glob.encode() for glob in globs)
                # A path can be composed: Path("packages") / "ui" / "src".
                # Search for a stable package-name segment before AST inspection.
                leaf = posixpath.basename(owner(path)).encode()
                if leaf:
                    file_tokens[path].extend(quote + leaf + quote for quote in (b'"', b"'"))
            for target, sources in references(scan, file_tokens).items():
                for path in sources:
                    if path not in files or path.endswith(SCRIPT_EXTENSIONS):
                        continue
                    if path.endswith(".py"):
                        try:
                            literals = {literal for node in ast.walk(ast.parse(files[path]))
                                        if (literal := _literal_python_path(node)) is not None}
                        except (SyntaxError, ValueError, RecursionError):
                            literals = None
                        if literals is not None and not (
                            literals & file_literals[target]
                            or any(value.startswith(directory_globs[target]) for value in literals)
                        ):
                            continue
                        reached_python.add(path)
                    reverse[owner(target)].add(vertex(path))
            pending = list(roots)
            reached = set(roots)
            while pending:
                for consumer in reverse[pending.pop()] - reached:
                    reached.add(consumer)
                    pending.append(consumer)
            affected.update("." if node.startswith(":") else node for node in reached)
            if files is scan.files and hasattr(scan, "rules"):
                scan.rules.update({"pnpm-workspace.yaml", "pnpm-lock.yaml", "package.json"})
                scan.rules.update(p + "/package.json" for p in members - {"."})
                scan.rules.update(configs)
    except (AttributeError, KeyError, TypeError, ValueError, UnicodeError):
        return set(), set(), set()
    return modules, affected, reached_python
