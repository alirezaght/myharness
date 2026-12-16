"""Optional tree-sitter AST backend for polyglot context, slop, risk, and mutation checks (#328).

Preserves Harness's zero required third-party dependencies:
- When `tree_sitter` and a language grammar (`tree_sitter_typescript`, `tree_sitter_javascript`,
  `tree_sitter_go`, or `tree_sitter_language_pack`) are installed, parses JS/TS/TSX/Go into a real
  syntax tree for accurate symbol boundaries, nested methods, shared state (`loads`/`assigns`),
  imports, AST-level risk signals, and AST-level mutants.
- When absent, every entry point returns `None` / `False` and callers degrade cleanly to the
  existing Python `ast` + regex fallback with zero errors.
"""

import functools
import importlib
import re
from pathlib import PurePosixPath

EXT_TO_LANG = {
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
}

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})

_TS_KEYWORDS = {
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "return",
    "throw",
    "new",
    "typeof",
    "delete",
    "void",
    "await",
    "yield",
    "import",
    "export",
    "from",
    "as",
    "in",
    "of",
    "function",
    "class",
    "const",
    "let",
    "var",
    "func",
    "type",
    "struct",
    "interface",
    "package",
    "defer",
    "go",
    "select",
    "case",
    "default",
    "true",
    "false",
    "null",
    "undefined",
    "nil",
    "this",
    "super",
}

_COMPARE_FLIPS = {
    "<=": "<",
    "<": "<=",
    ">=": ">",
    ">": ">=",
    "===": "!==",
    "!==": "===",
    "==": "!=",
    "!=": "==",
}
_LOGIC_FLIPS = {"&&": "||", "||": "&&"}
_BOOL_FLIPS = {"true": "false", "false": "true"}

_IO_CALL = re.compile(
    r"(?i)(?:^|\.)(?:fetch|axios|query|execute|exec|get|post|put|patch|delete|request|send|"
    r"findOne|findMany|save|insert|update|Query|Exec|Get|Post|Do)$"
)
_PATH_JOIN = re.compile(r"(?:^|\.)(?:join|resolve|Join)$")
_BOUNDARY_CHECK = re.compile(r"\b(?:startsWith|HasPrefix|relative|Rel|isAbsolute|IsAbs)\b|\.\.")


def lang_of(path):
    return EXT_TO_LANG.get(PurePosixPath(str(path)).suffix.lower())


def _load_parser(lang):
    """Load a tree-sitter Parser for `lang`, or return None if unavailable."""
    try:
        pack = importlib.import_module("tree_sitter_language_pack")
        getter = getattr(pack, "get_parser", None)
        if callable(getter):
            return getter(lang)
    except Exception:  # noqa: BLE001
        pass
    try:
        ts = importlib.import_module("tree_sitter")
    except Exception:  # noqa: BLE001
        return None
    language_obj = None
    try:
        if lang in ("typescript", "tsx"):
            mod = importlib.import_module("tree_sitter_typescript")
            fn = getattr(mod, "language_tsx" if lang == "tsx" else "language_typescript", None)
            if callable(fn):
                language_obj = ts.Language(fn())
        elif lang == "javascript":
            mod = importlib.import_module("tree_sitter_javascript")
            language_obj = ts.Language(mod.language())
        elif lang == "go":
            mod = importlib.import_module("tree_sitter_go")
            language_obj = ts.Language(mod.language())
    except Exception:  # noqa: BLE001
        return None
    if language_obj is None:
        return None
    try:
        return ts.Parser(language_obj)
    except TypeError:
        parser = ts.Parser()
        parser.set_language(language_obj)
        return parser


@functools.cache
def _cached_parser(lang):
    return _load_parser(lang)


def clear_cache():
    _cached_parser.cache_clear()


def available_languages():
    """Tuple of language names with an importable tree-sitter parser."""
    return tuple(sorted({lang for lang in set(EXT_TO_LANG.values()) if _cached_parser(lang)}))


def supports(path):
    """Whether `path` has an active tree-sitter parser in this environment."""
    lang = lang_of(path)
    return bool(lang and _cached_parser(lang) is not None)


def _node_text(node, source_bytes):
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _child_by_field(node, name):
    getter = getattr(node, "child_by_field_name", None)
    return getter(name) if callable(getter) else None


def _walk(node):
    yield node
    for child in getattr(node, "children", ()) or ():
        yield from _walk(child)


def _strip_quotes(text):
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"', "`"):
        return text[1:-1]
    return text


def _call_name(node, src):
    fn = _child_by_field(node, "function")
    if fn is None:
        for ch in getattr(node, "children", ()) or ():
            if ch.type not in ("arguments", "argument_list"):
                fn = ch
                break
    if fn is None:
        return None
    if fn.type in ("identifier", "property_identifier", "field_identifier"):
        return _node_text(fn, src)
    if fn.type in ("member_expression", "selector_expression"):
        prop = _child_by_field(fn, "property") or _child_by_field(fn, "field")
        if prop is not None:
            return _node_text(prop, src)
        raw = _node_text(fn, src)
        return raw.rsplit(".", 1)[-1]
    return None


def _full_call_expr(node, src):
    fn = _child_by_field(node, "function")
    if fn is None:
        return ""
    return _node_text(fn, src).strip()


def _extract_body_details(body_node, src, own_name):
    calls, loads, requests, local_assigns = set(), set(), set(), {}
    for sub in _walk(body_node):
        t = sub.type
        if t == "call_expression":
            cname = _call_name(sub, src)
            if cname and cname.lower() in HTTP_METHODS:
                fn = _child_by_field(sub, "function")
                args = _child_by_field(sub, "arguments")
                if fn is not None and fn.type in ("member_expression", "selector_expression"):
                    arg = next(
                        (
                            ch
                            for ch in getattr(args, "children", ())
                            if ch.type not in ("(", "comment")
                        ),
                        None,
                    )
                    if arg is not None and arg.type in (
                        "string",
                        "template_string",
                        "interpreted_string_literal",
                        "raw_string_literal",
                    ):
                        path = _strip_quotes(_node_text(arg, src))
                        if path.startswith("/") and len(path) <= 200:
                            requests.add((cname.lower(), path))
                            continue
            if cname and cname not in _TS_KEYWORDS and cname != own_name:
                calls.add(cname)
        elif t in ("identifier", "property_identifier", "field_identifier"):
            name = _node_text(sub, src)
            if name and name not in _TS_KEYWORDS and name != own_name:
                loads.add(name)
        elif t in ("variable_declarator", "short_var_declaration", "assignment_expression"):
            lhs = _child_by_field(sub, "name") or _child_by_field(sub, "left")
            if lhs is not None and lhs.type == "identifier":
                local_assigns.setdefault(_node_text(lhs, src), sub.start_point[0] + 1)
    return sorted(calls), sorted(loads - calls)[:80], sorted(requests)[:60], local_assigns


def _is_test_symbol(name, lang):
    if lang == "go":
        return name.startswith(("Test", "Benchmark", "Example"))
    return name in ("test", "it")


def extract_facts(path, text, parser=None):
    """Extract context-graph facts using tree-sitter, or return None if unavailable."""
    lang = lang_of(path)
    if not lang:
        return None
    parser = parser or _cached_parser(lang)
    if parser is None:
        return None
    src = text.encode("utf-8", "replace")
    tree = parser.parse(src)
    root = tree.root_node
    lines = text.splitlines()
    symbols, imports, module_assigns = [], [], {}

    def record_symbol(node, name, kind, stack, body_node=None):
        if not name or name in _TS_KEYWORDS:
            return
        line = node.start_point[0] + 1
        end = max(line, node.end_point[0] + 1)
        sig = lines[line - 1].strip()[:160] if 1 <= line <= len(lines) else name
        calls, loads, requests, local = _extract_body_details(body_node or node, src, name)
        symbols.append(
            dict(
                name=name,
                qual=".".join([*stack, name]),
                kind="test" if _is_test_symbol(name, lang) else kind,
                line=line,
                end=end,
                sig=sig,
                doc="",
                calls=calls,
                loads=loads,
                requests=requests,
                keys=[],
                decorators=[],
                assigns=local,
            )
        )

    def visit(node, stack, top_level):
        t = node.type
        if t in ("import_statement", "import_spec"):
            source_node = _child_by_field(node, "source") or _child_by_field(node, "path")
            if source_node is not None:
                imp = _strip_quotes(_node_text(source_node, src))
                if imp:
                    imports.append(imp)
            return
        if t == "call_expression":
            cname = _call_name(node, src)
            if cname == "require":
                for sub in _walk(node):
                    if sub.type in ("string", "string_fragment"):
                        val = _strip_quotes(_node_text(sub, src))
                        if val.startswith("."):
                            imports.append(val)
                            break
            elif cname in ("test", "it", "describe"):
                # JS/TS test block: `test("works", () => { ... })`
                args = _child_by_field(node, "arguments")
                label = None
                if args is not None:
                    for ch in getattr(args, "children", ()) or ():
                        if ch.type in ("string", "template_string"):
                            label = _strip_quotes(_node_text(ch, src))[:80]
                            break
                if label and cname in ("test", "it"):
                    record_symbol(node, label, "test", stack)
                    return

        if t in ("class_declaration", "interface_declaration", "type_spec"):
            name_node = _child_by_field(node, "name")
            name = _node_text(name_node, src) if name_node else ""
            if name:
                record_symbol(node, name, "class", stack)
                for ch in getattr(node, "children", ()) or ():
                    visit(ch, [*stack, name], False)
                return

        if t in ("function_declaration", "method_definition", "method_declaration"):
            name_node = _child_by_field(node, "name")
            name = _node_text(name_node, src) if name_node else ""
            rec_stack = list(stack)
            if t == "method_declaration":
                recv = _child_by_field(node, "receiver")
                if recv is not None:
                    for sub in _walk(recv):
                        if sub.type == "type_identifier":
                            rec_stack = [_node_text(sub, src)]
                            break
            record_symbol(node, name, "function", rec_stack)
            return

        if t == "variable_declarator":
            name_node = _child_by_field(node, "name")
            val_node = _child_by_field(node, "value")
            if name_node is not None and name_node.type == "identifier":
                vname = _node_text(name_node, src)
                if val_node is not None and val_node.type in (
                    "arrow_function",
                    "function_expression",
                    "function",
                ):
                    record_symbol(node, vname, "function", stack, body_node=val_node)
                    return
                if top_level:
                    module_assigns.setdefault(vname, node.start_point[0] + 1)

        if top_level and t in ("var_spec", "const_spec"):
            name_node = _child_by_field(node, "name")
            if name_node is not None:
                module_assigns.setdefault(_node_text(name_node, src), node.start_point[0] + 1)

        for ch in getattr(node, "children", ()) or ():
            next_top = top_level and t in (
                "program",
                "source_file",
                "export_statement",
                "lexical_declaration",
                "variable_declaration",
                "var_declaration",
                "const_declaration",
                "import_declaration",
                "import_spec_list",
            )
            visit(ch, stack, next_top)

    visit(root, [], True)
    return dict(symbols=symbols, imports=imports, assigns=module_assigns)


def _splice(source_bytes, start_byte, end_byte, replacement):
    return (
        source_bytes[:start_byte] + replacement.encode("utf-8") + source_bytes[end_byte:]
    ).decode("utf-8", "replace")


def ast_mutants(path, text, changed_lines, parser=None):
    """Generate AST-level mutants for changed lines in JS/TS/Go, or return None if unavailable."""
    lang = lang_of(path)
    if not lang:
        return None
    parser = parser or _cached_parser(lang)
    if parser is None:
        return None
    src = text.encode("utf-8", "replace")
    tree = parser.parse(src)
    found = []

    for node in _walk(tree.root_node):
        line = node.start_point[0] + 1
        if line not in changed_lines:
            continue
        t = node.type
        if t == "binary_expression":
            op = _child_by_field(node, "operator")
            if op is None:
                for ch in getattr(node, "children", ()) or ():
                    raw = _node_text(ch, src)
                    if raw in _COMPARE_FLIPS or raw in _LOGIC_FLIPS:
                        op = ch
                        break
            if op is not None:
                raw_op = _node_text(op, src)
                if raw_op in _COMPARE_FLIPS:
                    alt = _COMPARE_FLIPS[raw_op]
                    found.append(
                        dict(
                            path=path,
                            line=line,
                            kind="compare",
                            description=f"`{raw_op}` is changed to `{alt}`",
                            source=_splice(src, op.start_byte, op.end_byte, alt),
                        )
                    )
                elif raw_op in _LOGIC_FLIPS:
                    alt = _LOGIC_FLIPS[raw_op]
                    found.append(
                        dict(
                            path=path,
                            line=line,
                            kind="negate",
                            description=f"`{raw_op}` is changed to `{alt}`",
                            source=_splice(src, op.start_byte, op.end_byte, alt),
                        )
                    )
            right = _child_by_field(node, "right")
            if right is not None and right.type in ("number", "int_literal"):
                raw_num = _node_text(right, src)
                if raw_num.isdigit():
                    shifted = str(int(raw_num) + 1)
                    found.append(
                        dict(
                            path=path,
                            line=line,
                            kind="bound",
                            description=f"bound `{raw_num}` is shifted to `{shifted}`",
                            source=_splice(src, right.start_byte, right.end_byte, shifted),
                        )
                    )
        elif t in ("true", "false"):
            raw = _node_text(node, src)
            if raw in _BOOL_FLIPS:
                alt = _BOOL_FLIPS[raw]
                found.append(
                    dict(
                        path=path,
                        line=line,
                        kind="negate",
                        description=f"`{raw}` is changed to `{alt}`",
                        source=_splice(src, node.start_byte, node.end_byte, alt),
                    )
                )
        elif t == "if_statement":
            # Guard drop: an `if (...) { return ... }` on a changed line
            cons = _child_by_field(node, "consequence")
            if cons is not None and any(sub.type == "return_statement" for sub in _walk(cons)):
                found.append(
                    dict(
                        path=path,
                        line=line,
                        kind="guard",
                        description="early-return guard is removed",
                        source=_splice(src, node.start_byte, node.end_byte, ""),
                    )
                )
    return found


def ast_risk_signals(path, text, added_lines, parser=None):
    """AST-level risk checks (`n_plus_one`, `path_traversal`) for JS/TS/Go, or None."""
    lang = lang_of(path)
    if not lang:
        return None
    parser = parser or _cached_parser(lang)
    if parser is None:
        return None
    src = text.encode("utf-8", "replace")
    tree = parser.parse(src)
    lines = text.splitlines()
    signals = []
    loop_types = {
        "for_statement",
        "for_in_statement",
        "for_of_statement",
        "while_statement",
        "do_statement",
    }

    def scan(node, in_loop):
        now_loop = in_loop or node.type in loop_types
        if node.type == "call_expression":
            line = node.start_point[0] + 1
            if line in added_lines:
                expr = _full_call_expr(node, src)
                row = lines[line - 1].strip() if 1 <= line <= len(lines) else expr
                if in_loop and _IO_CALL.search(expr):
                    signals.append(("n_plus_one", line, row))
                if _PATH_JOIN.search(expr):
                    args = _child_by_field(node, "arguments")
                    if args is not None:
                        has_dyn = any(
                            ch.type in ("identifier", "member_expression", "selector_expression")
                            for ch in getattr(args, "children", ()) or ()
                        )
                        window = "\n".join(lines[max(0, line - 3) : min(len(lines), line + 5)])
                        if has_dyn and not _BOUNDARY_CHECK.search(window):
                            signals.append(("path_traversal", line, row))
        for ch in getattr(node, "children", ()) or ():
            scan(ch, now_loop)

    scan(tree.root_node, False)
    return signals
