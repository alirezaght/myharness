"""Per-blob analysis facts: pure functions of one file's bytes (#25).

Everything here depends only on its arguments, never on repository or run state, so
the fact store can key a result by the blob's content hash and this module's code
digest (it imports no other AL module, so its digest is its own bytes). Repository-dependent interpretation (module
ownership, units, reach) replays these facts in the Python import analysis. Keep this module free of AL module names."""
import ast
import re
from collections import defaultdict


def _trie_pattern(tokens):
    """A regex matching, at one position, the longest token that starts there.

    Shared prefixes are factored so the engine does O(token length) work per
    position instead of trying every token; single-child chains stay literal so
    nesting depth is the number of branch points, not the token length."""
    trie = {}
    for token in tokens:
        node = trie
        for byte in token:
            node = node.setdefault(byte, {})
        node[None] = True

    def emit(node):
        branches = []
        for byte in sorted(k for k in node if k is not None):
            run = bytes([byte]);child = node[byte]
            while None not in child and len(child) == 1:
                (next_byte, child), = child.items();run += bytes([next_byte])
            branches.append(re.escape(run) + emit(child))
        if not branches:
            return b''
        body = branches[0] if len(branches) == 1 else b'(?:' + b'|'.join(branches) + b')'
        # Greedy optional continuation: the longest token at a position wins over its prefixes.
        return b'(?:' + body + b')?' if None in node else body
    return re.compile(emit(trie))


class TokenFinder:
    """Every token occurring (as a substring) in a byte string, in one regex scan.

    Equivalent to `{t for t in tokens if t in data}`: each search reports the
    longest token at the leftmost remaining start position, and every token that
    is a prefix of a reported match also occurs there."""
    def __init__(self, tokens):
        self.tokens = frozenset(t for t in tokens if t)
        self.pattern = _trie_pattern(sorted(self.tokens)) if self.tokens else None

    def present(self, data):
        if self.pattern is None:
            return set()
        found = set();position = 0;search = self.pattern.search
        while True:
            match = search(data, position)
            if match is None:
                return found
            longest = match.group(0);start = match.start()
            found.update(longest[:k] for k in range(1, len(longest) + 1) if longest[:k] in self.tokens)
            position = start + 1


# Bytes that never occur in a literal path token (whitespace, NUL and code punctuation).
SEPARATORS = b'\x00\t\n\x0b\x0c\r ()[]{},;:=<>!?*&|^`\\#'
_SPLIT = re.compile(b'[' + re.escape(SEPARATORS) + b']+')


def token_safe(token):
    """Whether `token in data` can be answered from `reference_runs(data)`."""
    return bool(token) and not any(b in SEPARATORS for b in token)


def reference_runs(data):
    """The distinct maximal separator-free runs of a blob, NUL-joined.

    For every token without separator bytes, `token in data` equals
    `token in reference_runs(data)`: an occurrence never spans a separator, and the
    joining NUL is itself a separator, so no occurrence spans two runs."""
    return b'\0'.join(sorted({run for run in _SPLIT.split(data) if run}))


def parse(data):
    """One Python syntax tree; never memoized, so no repository-sized AST pool is retained."""
    return ast.parse(data)


def _lineno(node):
    return getattr(node, 'lineno', None)


def import_events(data, module, package):
    """The import observations of one Python source, in visit order.

    Events: ['i', line, target, reason] an uncertainty; ['r', name, line, dynamic] a
    resolved import name (None when not a literal module); ['m', name, line] a
    from-import member that is resolved only when some module owns it."""
    events = []

    def issue(node, target, reason):
        events.append(['i', _lineno(node), target, reason])

    def resolve(name, node, dynamic=False):
        events.append(['r', name if isinstance(name, str) else None, _lineno(node), dynamic])

    try:
        tree = parse(data)
    except (SyntaxError, UnicodeError, ValueError, RecursionError):
        issue(ast.Pass(), None, 'source AST unavailable');return events
    children = {};pending = [tree];occurrences = 0
    while pending:
        node = pending.pop();occurrences += 1
        if occurrences > 100000:
            issue(tree, None, 'source AST complexity limit');return events
        # Shared ctx/operator nodes still count at every occurrence.
        if node not in children:children[node] = tuple(ast.iter_child_nodes(node))
        pending.extend(children[node])

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.aliases = {};self.tainted = set()

        def generic_visit(self, node):
            for child in children[node]:self.visit(child)

        def scope(self, node):
            saved = self.aliases, self.tainted;self.aliases = dict(self.aliases);self.tainted = set(self.tainted)
            body = node.body if hasattr(node, 'body') else []
            # Binding analysis is deliberately conservative across branches/order.
            imports = {};writes = defaultdict(int);alias_dependencies = {}

            def bindings(nodes, conditional=False):
                for n in nodes:
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                        if hasattr(n, 'name'):
                            writes[n.name] += 1
                        continue
                    if isinstance(n, (ast.Assign, ast.AnnAssign)):
                        value = n.value
                        alias = None
                        if isinstance(value, ast.Name) and (value.id == '__import__' or self.aliases.get(value.id) in {'function', 'builtin'} or imports.get(value.id) in {'function', 'builtin'}):
                            alias = 'builtin' if value.id == '__import__' else imports.get(value.id, self.aliases.get(value.id))
                        elif isinstance(value, ast.Attribute) and value.attr == 'import_module':
                            alias = 'function' if isinstance(value.value, ast.Name) and imports.get(value.value.id, self.aliases.get(value.value.id)) == 'module' else 'unknown'
                        for target in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                            if alias and isinstance(target, ast.Name):
                                imports[target.id] = alias
                                alias_dependencies[target.id] = value.id if isinstance(value, ast.Name) else value.value.id if isinstance(value.value, ast.Name) else None
                            if isinstance(target, ast.Attribute) and target.attr == 'path':
                                issue(n, None, 'runtime search path assignment')
                    if isinstance(n, ast.Import):
                        for a in n.names:
                            name = a.asname or a.name.split('.')[0];writes[name] += 1
                            if a.name == 'importlib':
                                imports[name] = 'module'
                            if conditional:
                                writes[name] += 2
                    elif isinstance(n, ast.ImportFrom):
                        for a in n.names:
                            name = a.asname or a.name;writes[name] += 1
                            if n.module == 'importlib' and a.name == 'import_module':
                                imports[name] = 'function'
                            if n.module == 'builtins' and a.name == '__import__':
                                imports[name] = 'builtin'
                            if conditional:
                                writes[name] += 2
                    elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                        writes[n.id] += 1
                    elif isinstance(n, (ast.Global, ast.Nonlocal)):
                        for name in n.names:
                            writes[name] += 2
                    elif isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del)) and isinstance(n.value, ast.Name):
                        writes[n.value.id] += 2
                    if conditional and isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                        writes[n.id] += 2
                    bindings(children[n], conditional or isinstance(n, (ast.If, ast.Try, ast.For, ast.While, ast.With, ast.Match)))
            bindings(body)
            if hasattr(node, 'args'):
                for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                    writes[arg.arg] += 2
                for arg in (node.args.vararg, node.args.kwarg):
                    if arg:
                        writes[arg.arg] += 2
            self.tainted.update(name for name, count in writes.items() if count > 1 or name not in imports)
            self.tainted.difference_update(name for name, count in writes.items() if count == 1 and name in imports)
            self.aliases.update(imports)
            while True:
                tainted = {name for name, dependency in alias_dependencies.items() if dependency in self.tainted or imports[name] == 'unknown'}
                if tainted <= self.tainted:
                    break
                self.tainted.update(tainted)
            for n in body:
                self.visit(n)
            self.aliases, self.tainted = saved
        visit_Module = scope
        visit_FunctionDef = scope
        visit_AsyncFunctionDef = scope
        visit_ClassDef = scope

        def visit_Lambda(self, node):
            if any(isinstance(n, ast.Call) for n in ast.walk(node)):
                issue(node, None, 'lambda dynamic binding context unsupported')

        def visit_Import(self, node):
            for a in node.names:
                resolve(a.name, node)

        def visit_ImportFrom(self, node):
            base = node.module or ''
            if node.level:
                parts = module.split('.') if package else module.split('.')[:-1]
                if node.level > len(parts):
                    issue(node, base, 'relative import escapes package');return
                base = '.'.join(parts[:len(parts) - node.level + 1] + ([base] if base else []))
            resolve(base, node)
            for a in node.names:
                if a.name != '*':
                    events.append(['m', base + '.' + a.name if base else a.name, _lineno(node)])

        def primitive(self, node):
            return isinstance(node, ast.Name) and (node.id == '__import__' or self.aliases.get(node.id) in {'function', 'builtin', 'module', 'unknown'}) or isinstance(node, ast.Attribute) and node.attr in {'import_module', '__import__'}

        def visit_Assign(self, node):
            if isinstance(node.value, (ast.List, ast.Tuple, ast.Set, ast.Dict)) and any(self.primitive(n) for n in ast.walk(node.value)):
                issue(node, None, 'import primitive escapes through a container')
            self.generic_visit(node)

        def visit_Return(self, node):
            if self.primitive(node.value):
                issue(node, None, 'import primitive escapes through a return value')
            self.generic_visit(node)

        def visit_Call(self, node):
            if isinstance(node.func, ast.Name) and node.func.id == 'getattr' and node.args and (self.primitive(node.args[0]) or len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and node.args[1].value in {'import_module', '__import__'}):
                issue(node, None, 'reflective import primitive binding is unsupported')
            if any(self.primitive(n) for n in [*node.args, *(k.value for k in node.keywords)]):
                issue(node, None, 'import primitive escapes as a call argument')
            fn = node.func;recognized = False;suspected = False
            if isinstance(fn, ast.Name):
                kind = self.aliases.get(fn.id)
                recognized = (fn.id == '__import__' or kind in {'function', 'builtin'}) and fn.id not in self.tainted
                suspected = fn.id == '__import__' or kind in {'function', 'builtin', 'unknown'}
            elif isinstance(fn, ast.Attribute):
                recognized = isinstance(fn.value, ast.Name) and self.aliases.get(fn.value.id) == 'module' and fn.value.id not in self.tainted and fn.attr == 'import_module'
                suspected = fn.attr in {'import_module', '__import__', 'exec_module', 'load_module', 'spec_from_file_location'}
                if fn.attr in {'append', 'insert', 'extend'} and isinstance(fn.value, ast.Attribute) and fn.value.attr == 'path':
                    issue(node, None, 'runtime search path mutation')
            if recognized:
                target = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
                if isinstance(target, str) and target.startswith('.'):
                    package_name = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else next((k.value.value for k in node.keywords if k.arg == 'package' and isinstance(k.value, ast.Constant)), None)
                    if isinstance(package_name, str):
                        level = len(target) - len(target.lstrip('.'));parts = package_name.split('.')
                        target = '.'.join(parts[:len(parts) - level + 1] + [target.lstrip('.')]) if level <= len(parts) else None
                    else:
                        target = None
                if isinstance(fn, ast.Name) and (fn.id == '__import__' or self.aliases.get(fn.id) == 'builtin'):
                    level = next((k.value.value if isinstance(k.value, ast.Constant) else None for k in node.keywords if k.arg == 'level'), 0)
                    if len(node.args) > 4:
                        level = node.args[4].value if isinstance(node.args[4], ast.Constant) else None
                    if level != 0 or len(node.args) > 1 or any(k.arg in {'globals', 'locals'} for k in node.keywords):
                        issue(node, target, 'builtin import context/relative level is unsupported');target = None
                resolve(target, node, True)
            elif suspected:
                issue(node, None, 'dynamic import binding is shadowed or unsupported')
            if isinstance(fn, ast.Name) and fn.id in {'eval', 'exec'}:
                issue(node, None, 'runtime code execution can introduce imports')
            self.generic_visit(node)
    Visitor().visit(tree)
    return events


# ---------------------------------------------------------------- code edges (#11, #34)
#
# Import and HTTP endpoint edges of one source file: the single analyser behind AL's code
# facts and the Harness knowledge graph (which queries them through `facts`). An edge is
# [relation, target, value, start byte, end byte, text]: relation is imports, serves-endpoint
# or calls-endpoint; target is path:<repository path>, import:<specifier as written>,
# module:<dotted module> or endpoint:<normalized route>. Script specifiers are recorded as
# written (relative ones normalized against the importing file); resolving them needs the
# repository layout, which the code facts module does.

CODE_SUFFIXES = frozenset({'.py', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts', '.vue', '.svelte',
                           '.astro'})
SCRIPT_SUFFIXES = CODE_SUFFIXES - {'.py'}
SCRIPT_EXTENSIONS = (*sorted(SCRIPT_SUFFIXES), '.d.ts')

# ESM static imports/re-exports, side-effect imports, dynamic import(), CommonJS require() and
# TypeScript `import x = require()`. Comments are blanked first so commented-out code is inert.
_SCRIPT_IMPORT = re.compile(
    r"""(?:\bimport\s+(?:type\s+)?(?:[\w$*{}\s,]+?\s+from\s+)?"""
    r"""|\bexport\s+(?:type\s+)?(?:\*(?:\s+as\s+[\w$]+)?|\{[^}]*\})\s+from\s+"""
    r"""|\bimport\s*\(\s*|\brequire\s*\(\s*)(["'`])([^"'`\n]+)\1""")
_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\\\w\"'])//[^\n]*", re.S)
_HTTP_METHODS = ('get', 'post', 'put', 'patch', 'delete', 'head', 'options')
_SERVER_RECEIVER = re.compile(r'^(?:app|api|router|server|routes?|fastify|hono|\w*router|\w*app)$', re.I)
# fetch("/x"), axios.get("/x"), client.post(`/x/${id}`), $fetch("/x"), useFetch("/x")
_SCRIPT_CALL = re.compile(
    r"""(?:\b([\w$]+)\s*\.\s*(get|post|put|patch|delete|head|options|request)"""
    r"""|\b(fetch|\$fetch|useFetch|ofetch|ky|axios|request))\s*(?:<[^>()]*>)?\s*\(\s*"""
    r"""(["'`])([^"'`\n]*)\4(\s*,\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[\w$]+\s*=>))?""")
_PY_ROUTE_ATTRS = {*_HTTP_METHODS, 'route', 'api_route', 'websocket', 'api_view'}
_PY_CALL_ATTRS = {*_HTTP_METHODS, 'request', 'stream', 'fetch', 'urlopen'}


def endpoint_path(value):
    """Normalize a literal URL or route to a comparable path, or None when it is not one."""
    value = value.strip()
    match = re.match(r'^(?:[a-z][a-z0-9+.-]*:)?//[^/]*(/.*)?$', value, re.I)
    if match:
        value = match.group(1) or '/'
    elif value.startswith('{}') or value.startswith('${'):
        # A base URL from configuration followed by a path: keep the path.
        value = re.sub(r'^(?:\$\{[^}]*\}|\{\})', '', value)
    if not value.startswith('/'):
        return None
    value = re.split(r'[?#]', value, maxsplit=1)[0]
    value = re.sub(r'\$\{[^}]*\}|\{[^}/]*\}|<[^>/]*>|(?<=/):[A-Za-z_]\w*', '{}', value)
    value = re.sub(r'/+', '/', value).rstrip('/') or '/'
    if not re.search(r'[A-Za-z0-9]', value) or len(value) > 512:
        return None
    return value


def segments_match(left, right):
    """Same route, allowing a gateway/base prefix on either side (two or more segments)."""
    a, b = left.strip('/').split('/'), right.strip('/').split('/')
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) < 2 and len(a) != len(b):
        return False
    tail = longer[len(longer) - len(shorter):]
    return all(x == y or '{}' in (x, y) for x, y in zip(shorter, tail))


def _byte_offsets(text):
    if text.isascii():
        return lambda index: index
    return lambda index: len(text[:index].encode())


def script_edges(locator, text):
    """Imports and endpoint use of a JavaScript/TypeScript (or component) source."""
    import posixpath
    blank = _COMMENT.sub(lambda m: re.sub(r'[^\n]', ' ', m[0]), text)
    offset = _byte_offsets(text)
    edges, seen = [], set()
    directory = posixpath.dirname(locator)
    for match in _SCRIPT_IMPORT.finditer(blank):
        specifier = match.group(2)
        if '${' in specifier:
            continue
        if specifier.startswith('.'):
            target = posixpath.normpath(posixpath.join(directory, specifier))
            obj = 'import:' + specifier if target.startswith('..') else 'path:' + target
        else:
            obj = 'import:' + specifier
        key = (obj, match.start())
        if key in seen:
            continue
        seen.add(key)
        edges.append(['imports', obj, {'specifier': specifier}, offset(match.start()), offset(match.end()),
                      text[match.start():match.end()]])
    for match in _SCRIPT_CALL.finditer(blank):
        receiver, method, function = match.group(1), match.group(2), match.group(3)
        path = endpoint_path(match.group(5))
        if not path:
            continue
        serves = bool(method and method != 'request' and (_SERVER_RECEIVER.match(receiver or '') or match.group(6)))
        edges.append(['serves-endpoint' if serves else 'calls-endpoint', 'endpoint:' + path,
                      {'method': (method or function or '').lower()}, offset(match.start()), offset(match.end()),
                      text[match.start():match.end()]])
    return edges


def _string_value(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return ''.join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else '{}'
                       for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _string_value(node.left), _string_value(node.right)
        if left is not None or right is not None:
            return (left if left is not None else '{}') + (right if right is not None else '{}')
    return None


def _line_offsets(raw):
    offsets = [0]
    for line in raw.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def python_endpoint_edges(raw, tree=None):
    """Routes a Python module serves (decorators) and endpoints it calls (HTTP clients)."""
    if tree is None:
        tree = ast.parse(raw)
    offsets = _line_offsets(raw)
    edges, decorators = [], set()

    def add(relation, node, path, method):
        # ast column offsets are UTF-8 byte offsets within the line.
        start = offsets[node.lineno - 1] + node.col_offset
        end = offsets[node.end_lineno - 1] + node.end_col_offset
        start, end = min(start, len(raw)), min(max(end, start), len(raw))
        edges.append([relation, 'endpoint:' + path, {'method': method}, start, end,
                      raw[start:end].decode('utf-8', 'ignore')[:1024]])

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                if (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                        and decorator.func.attr in _PY_ROUTE_ATTRS and decorator.args):
                    decorators.add(id(decorator))
                    path = endpoint_path(_string_value(decorator.args[0]) or '')
                    if path:
                        add('serves-endpoint', decorator, path, decorator.func.attr)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in decorators or not node.args:
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if name not in _PY_CALL_ATTRS:
            continue
        argument = node.args[1] if name == 'request' and len(node.args) > 1 else node.args[0]
        path = endpoint_path(_string_value(argument) or '')
        if path:
            add('calls-endpoint', node, path, name)
    return edges


def python_import_edges(locator, raw, tree):
    """`imports` edges of a Python module: module:<dotted name> as written (relative imports
    resolved against the file's own path), with the imported names of a from-import (a name
    may be a submodule, which consumers resolve)."""
    stem = locator[:-3] if locator.endswith('.py') else locator
    module = stem.replace('/', '.')
    if module.endswith('.__init__'):
        module = module[:-9]
    offsets = _line_offsets(raw)
    edges = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        start, end = offsets[node.lineno - 1], offsets[min(node.end_lineno, len(offsets) - 1)]
        fragment = raw[start:end].decode('utf-8', 'ignore')
        names = None
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        else:
            base = module.split('.') if locator.endswith('/__init__.py') else module.split('.')[:-1]
            if node.level:
                base = base[:len(base) - node.level + 1] if node.level <= len(base) + 1 else []
                target = '.'.join([*base, *([node.module] if node.module else [])])
            else:
                target = node.module or ''
            targets = [target] if target else []
            if node.module:
                names = {'names': sorted({alias.name for alias in node.names})}
            else:
                targets = ['.'.join(filter(None, [target, alias.name])) for alias in node.names]
        edges.extend(['imports', 'module:' + target, names, start, end, fragment] for target in targets)
    return edges


def code_edges(locator, data):
    """{'status', 'edges'} of one source: status is ok, syntax-error, undecodable or unsupported."""
    name = locator.rsplit('/', 1)[-1]
    suffix = '.' + name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if suffix not in CODE_SUFFIXES:
        return {'status': 'unsupported', 'edges': []}
    try:
        text = data.decode('utf-8')
    except UnicodeError:
        return {'status': 'undecodable', 'edges': []}
    if suffix != '.py':
        engineering, gaps = script_engineering_edges(locator, text)
        return {'status': 'ok', 'edges': script_edges(locator, text) + engineering, 'gaps': gaps}
    try:
        tree = parse(data)
    except (SyntaxError, ValueError, RecursionError):
        return {'status': 'syntax-error', 'edges': []}
    engineering, gaps = python_engineering_edges(locator, data, tree)
    return {'status': 'ok', 'edges': python_import_edges(locator, data, tree) + python_endpoint_edges(data, tree) + engineering, 'gaps': gaps}


# Bounded SSE observations. Positional edge records stay backward compatible; optional
# engineering metadata lives in value and is promoted by edge_rows.
def _engineering_edge(relation, subject, target, start, end, text, **metadata):
    return [relation, target, {'engineering': {'subject': subject, 'verification': 'source-backed', 'evidence_kind': 'static',
            **metadata}}, start, end, text[:1024]]


def python_engineering_edges(locator, raw, tree):
    module = locator[:-3].replace('/', '.')
    offsets = _line_offsets(raw)
    edges, gaps = [], []
    constants, writes = {}, defaultdict(int)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            writes[node.id] += 1
        if isinstance(node, ast.arg):
            writes[node.arg] += 2
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                constants[node.targets[0].id] = node.value.value

    def literal(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and writes[node.id] == 1:
            return constants.get(node.id)

    def span(node):
        return offsets[node.lineno - 1] + node.col_offset, offsets[node.end_lineno - 1] + node.end_col_offset

    def add(relation, subject, target, node, **metadata):
        start, end = span(node)
        edges.append(_engineering_edge(relation, subject, target, start, end,
                                       raw[start:end].decode('utf-8'), **metadata))

    # Only direct same-class self.method calls; never resolve a method by name globally.
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        methods = {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if len(methods) != sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in cls.body):
            continue
        calls, routes, events = defaultdict(set), [], []
        rebound = {n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute)
                   and isinstance(n.value, ast.Name) and n.value.id == 'self'
                   and isinstance(n.ctx, (ast.Store, ast.Del))}
        symbol = lambda name: 'symbol:' + module + ':' + cls.name + '.' + name
        for name, method in methods.items():
            nodes = []
            def visit(node):
                if node is not method and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    return
                nodes.append(node)
                for child in ast.iter_child_nodes(node):
                    visit(child)
            visit(method)
            self_safe = (method.args.args and method.args.args[0].arg == 'self'
                         and not any(isinstance(n, ast.Name) and n.id == 'self'
                                     and isinstance(n.ctx, (ast.Store, ast.Del)) for n in nodes))
            for node in nodes:
                if (self_safe and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == 'self'
                        and node.func.attr in methods and node.func.attr not in rebound):
                    calls[name].add(node.func.attr)
                    add('calls', symbol(name), symbol(node.func.attr), node)
                if isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq):
                    test = node.test
                    if isinstance(test.left, ast.Attribute) and test.left.attr == 'path':
                        path = literal(test.comparators[0])
                        # Recognize the actual route branch's direct handler invocation only.
                        if path and path.startswith('/'):
                            for statement in node.body:
                                call = statement.value if isinstance(statement, ast.Expr) else None
                                if (self_safe and isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                                        and isinstance(call.func.value, ast.Name) and call.func.value.id == 'self'
                                        and call.func.attr in methods and call.func.attr not in rebound):
                                    routes.append((path, call.func.attr, node.test))
                                    add('routes-to', 'endpoint:' + path, symbol(call.func.attr), node.test)
                if isinstance(node, ast.Return) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) and node.value.func.attr == 'encode':
                    frame = _string_value(node.value.func.value)
                    match = re.match(r'^event: ([A-Za-z0-9_.-]+)\ndata:', frame or '')
                    if match:
                        events.append((name, match[1], node))
                    elif frame and frame.startswith('event:'):
                        gaps.append({'status': 'unresolved', 'reason': 'sse-event-name-unresolved', 'start': span(node)[0]})
        for owner, event, node in events:
            matched = []
            for path, handler, route in routes:
                pending, seen = [handler], set()
                while pending:
                    current = pending.pop()
                    if current in seen:
                        continue
                    seen.add(current);pending.extend(calls[current] - seen)
                if owner in seen:
                    matched.append((path, route))
            if len(matched) == 1:
                path, route = matched[0]
                # Evidence includes the route declaration and the frame source. It remains a
                # static local call path, never a proof that a frame reaches a client.
                start = min(span(node)[0], span(route)[0]);end = max(span(node)[1], span(route)[1])
                edges.append(_engineering_edge('produces', symbol(owner), 'event:sse:' + path + '#' + event,
                             start, end, raw[start:end].decode('utf-8'), transport='sse', endpoint=path))
            else:
                gaps.append({'status': 'unresolved', 'reason': 'sse-producer-route-ambiguous', 'start': span(node)[0]})
    return edges, gaps


# Lex strings/comments as indivisible tokens so example code is never executable syntax.
_JS_TOKEN = re.compile(r'''/\*.*?\*/|//[^\n]*|/(?:\\.|[^/\\\n])+/[a-z]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|[A-Za-z_$][\w$]*|\.\.\.|\?\.|>>>=|\*\*=|&&=|\|\|=|\?\?=|<<=|>>=|[+*/%&|^-]=|\+\+|--|=>|===|!==|==|!=|[^\s]''', re.S)


def _js_delimiters(words):
    pairs, stack = {}, []
    closes = {')': '(', ']': '[', '}': '{'}
    for i, word in enumerate(words):
        if word in ('(', '[', '{'):
            stack.append(i)
        elif word in closes:
            if not stack or words[stack[-1]] != closes[word]:
                return None
            start = stack.pop();pairs[start] = i;pairs[i] = start
    return None if stack else pairs


def _js_pattern_writes(words, pairs):
    """Written roots in a bounded assignment-pattern grammar; unknown targets taint names.

    Keys, computed-key reads and default-value reads are not bindings. Every assignment
    pattern is inspected independently, including assignments nested in those expressions.
    """
    def names(start, end):
        return {word for word in words[start:end] if re.fullmatch(r'[A-Za-z_$][\w$]*', word)}

    def parts(start, end):
        first, i = start, start
        while i < end:
            if words[i] in ('(', '[', '{'):
                i = pairs[i] + 1
            elif words[i] == ',':
                yield first, i;first = i + 1;i += 1
            else:
                i += 1
        yield first, end

    def target(start, end, depth=0):
        if start >= end:
            return set()
        if depth > 32:
            return names(start, end)
        if words[start] == '...':
            return target(start + 1, end, depth + 1)
        first = words[start]
        if first in ('[', '{', '('):
            close = pairs[start]
            if close >= end or (close + 1 < end and words[close + 1] != '='):
                return names(start, end)
            if first == '(':
                return target(start + 1, close, depth + 1)
            written = set()
            for left, right in parts(start + 1, close):
                if first == '{' and left < right and words[left] != '...':
                    # A shorthand/default starts with its actual target. Other properties
                    # select their target after a top-level colon, skipping computed keys.
                    if left + 1 < right and words[left + 1] == '=':
                        written.update(target(left, right, depth + 1));continue
                    i = left
                    while i < right and words[i] != ':':
                        i = pairs[i] + 1 if words[i] in ('(', '[', '{') else i + 1
                    if i < right:
                        left = i + 1
                written.update(target(left, right, depth + 1))
            return written
        if re.fullmatch(r'[A-Za-z_$][\w$]*', first):
            if start + 1 == end or words[start + 1] in ('=', '.', '['):
                return {first}
        return names(start, end)

    written = set()
    keywords = {'return', 'yield', 'await', 'throw', 'case', 'of', 'in', 'const', 'let', 'var',
                'else', 'delete', 'typeof', 'void', 'new'}
    for start, close in pairs.items():
        if words[start] not in ('[', '{') or words[close+1:close+2] not in (['='], ['of'], ['in']):
            continue
        if words[start] == '[' and start and re.fullmatch(r'[A-Za-z_$][\w$]*', words[start-1]) and words[start-1] not in keywords:
            # A computed member write, not a standalone pattern: the receiver root is
            # uncertain even when the property name is calculated at runtime.
            root = start - 1
            while root >= 2 and words[root-1] == '.':
                root -= 2
            written.add(words[root])
        else:
            written.update(target(start, close + 1))
    return written


def script_engineering_edges(locator, text):
    tokens = [(m[0], m.start(), m.end()) for m in _JS_TOKEN.finditer(text)
              if not m[0].startswith(('//', '/*'))]
    words = [t[0] for t in tokens]
    pairs = _js_delimiters(words)
    if pairs is None:
        return [], [{'status': 'unresolved', 'reason': 'sse-lexical-scope-unresolved', 'start': 0}]
    # Embedded markup and legacy HTML comments need a language parser, not JS tokens.
    if ('EventSource' in words or 'addEventListener' in words) and (
            locator.endswith(('.jsx', '.tsx', '.vue', '.svelte', '.astro'))
            or '<!--' in text or re.search(r'</[A-Za-z]|/\s*>|<>|</>', text)):
        return [], [{'status': 'unresolved', 'reason': 'sse-language-context-unresolved', 'start': 0}]
    # Executed text can rebind a lexical receiver or replace its listener. Without
    # a call graph, even an eval in a nested function can affect a later registration.
    if 'addEventListener' in words and 'EventSource' in words:
        for i, word in enumerate(words):
            bare_eval = word == 'eval' and (not i or words[i-1] not in ('.', '?.'))
            template_eval = word.startswith('`') and '${' in word and re.search(r'\beval\b', word)
            if bare_eval or template_eval:
                return [], [{'status': 'unresolved', 'reason': 'sse-eval-binding-unresolved',
                             'start': _byte_offsets(text)(tokens[i][1])}]
    pattern_writes = _js_pattern_writes(words, pairs)
    offset = _byte_offsets(text)
    edges, gaps, constants = [], [], {}
    dynamic_scopes, reported_dynamic = [], set()
    for i, word in enumerate(words):
        if word != 'with' or words[i+1:i+2] != ['('] or i and words[i-1] in ('.', '?.'):
            continue
        body = pairs[i+1] + 1
        # Braced bodies have exact bounds. An unsupported unbraced statement may
        # contain control flow; conservatively keep the enclosing lexical tail unknown.
        enclosing = [end for start, end in pairs.items() if words[start] == '{' and start < i < end]
        end = pairs[body] if words[body:body+1] == ['{'] else min(enclosing, default=len(words))
        dynamic_scopes.append((body, end, i))
    def dynamic(i):
        found = False
        for start, end, marker in dynamic_scopes:
            if start <= i <= end:
                found = True
                if marker not in reported_dynamic:
                    reported_dynamic.add(marker)
                    gaps.append({'status': 'unresolved', 'reason': 'sse-dynamic-scope-unresolved', 'start': offset(tokens[marker][1])})
        return found
    def string(token):
        if len(token) >= 2 and token[0] in "\"'`" and token[-1] == token[0] and '\\' not in token and '${' not in token:
            return token[1:-1]
    # File-unique declarations only. Duplicate or reassigned identifiers are unsupported.
    parameters = set()
    for i, word in enumerate(words):
        if word == 'import' and words[i+1:i+2] != ['(']:
            end = i + 1
            while end < len(words) and words[end] != ';':
                if re.fullmatch(r'[A-Za-z_$][\w$]*', words[end]):
                    parameters.add(words[end])
                end += 1
        if word == 'function':
            j = i + 1
            while j < len(words) and words[j] not in ('(', '{', ';'):
                j += 1
            if j < len(words) and words[j] == '(':
                parameters.update(words[j+1:pairs[j]])
        if word == 'catch' and words[i+1:i+2] == ['(']:
            parameters.update(words[i+2:i+3])
        if word == '=>':
            if i and words[i-1] == ')':
                parameters.update(words[pairs[i-1]+1:i-1])
            elif i:
                parameters.add(words[i-1])
    # Object/class method parameters are bindings too. Control-flow parentheses are
    # expressions, while catch's single binding was handled above.
    for i, word in enumerate(words):
        if word != '(' or not i or words[i-1] in {'if', 'while', 'for', 'switch', 'with'}:
            continue
        j = pairs[i] + 1
        if words[j:j+1] in (['{'], [':']):
            parameters.update(words[i+1:j-1])
    assignments = {'=', '+=', '-=', '*=', '/=', '%=', '**=', '<<=', '>>=', '>>>=',
                   '&=', '|=', '^=', '&&=', '||=', '??='}
    def stores(name):
        return sum(word == name and i + 1 < len(words) and words[i+1] in assignments
                   for i, word in enumerate(words))
    def declarations(name):
        return sum(words[i] == name and i and words[i-1] in ('const', 'let', 'var', 'class', 'function')
                   for i in range(len(words)))
    def mutated(name):
        increment = any(word == name and (words[i+1:i+2] in (['++'], ['--'])
                        or i and words[i-1] in ('++', '--')) for i, word in enumerate(words))
        # Templates are opaque to the bounded lexer. Possible writes mentioning the
        # binding inside an interpolation are uncertainty, never a proven original binding.
        template_write = any(token.startswith('`') and '${' in token
                             and re.search(r'\b' + re.escape(name) + r'\b', token)
                             and re.search(r'(?<![=<>!])=(?!=|>)|\+\+|--|\b(?:of|in)\b', token)
                             for token in words)
        iteration = any(words[i] == name and words[i+1:i+2] in (['of'], ['in'])
                        for i in range(len(words)))
        listener_rebound = any(words[i:i+3] == [name, '.', 'addEventListener']
                               and words[i+3:i+4] and words[i+3] in assignments
                               for i in range(len(words)))
        return increment or name in pattern_writes or template_write or iteration or listener_rebound
    def unique(name):
        return stores(name) == 1 and declarations(name) == 1 and name not in parameters and not mutated(name)
    constructor_safe = 'EventSource' not in parameters and all(
        word != 'EventSource' or (i and words[i-1] == 'new') or words[i+1:i+2] == ['.']
        for i, word in enumerate(words))
    scopes = {start: end for start, end in pairs.items() if words[start] == '{'}
    def scope_end(i):
        enclosing = [end for start, end in scopes.items() if start < i < end]
        return min(enclosing, default=len(words))
    def statement(i):
        # For-loop headers and named function expressions are outside this subset.
        return i == 0 or words[i-1] in (';', '{', '}', 'export')
    def visible(declaration, use):
        return declaration < use < scope_end(declaration)
    for i in range(len(words) - 4):
        if statement(i) and words[i] == 'const' and words[i+2] == '=' and words[i+4] == ';' and unique(words[i+1]) and not dynamic(i):
            value = string(words[i+3])
            if value is not None:
                constants[words[i+1]] = (value, i)
    # A query helper's single conditional return may append only ?query or empty text.
    query_helpers = {}
    for i in range(len(words) - 5):
        if not statement(i) or words[i] != 'function' or words[i+2:i+5] != ['(', ')', '{']:
            continue
        depth, end = 1, i + 5
        while end < len(words) and depth:
            depth += (words[end] == '{') - (words[end] == '}');end += 1
        body = words[i+5:end-1]
        if body.count('return') == 1:
            tail = body[body.index('return')+1:]
            # Exact bounded ternary: return identifier ? `?key=${...}` : "";
            if (len(tail) == 6 and tail[1] == '?' and tail[3] == ':' and tail[5] == ';'
                    and tail[2].startswith(('"?', "'?", '`?')) and string(tail[4]) == ''):
                if dynamic(i) or any(dynamic(start) for start, _, _ in dynamic_scopes if i < start < end):
                    continue
                helper = words[i+1]
                if helper not in parameters and declarations(helper) == 1 and stores(helper) == 0 and not mutated(helper):
                    query_helpers[helper] = i
    bindings, constructors = {}, set()
    for i in range(len(words) - 7):
        if words[i] not in ('const', 'let') or words[i+2:i+6] != ['=', 'new', 'EventSource', '(']:
            continue
        constructors.add(i + 4)
        receiver = words[i+1]
        j = i + 6
        constant = constants.get(words[j])
        path = string(words[j]) or (constant[0] if constant and visible(constant[1], i) else None)
        tail = words[j+1:j+6]
        safe_tail = tail[:2] == [')', ';'] or (len(tail) == 5 and tail[0] == '+' and tail[1] in query_helpers and visible(query_helpers[tail[1]], i) and tail[2:] == ['(', ')', ')'] and words[j+6:j+7] == [';'])
        safe = not dynamic(i+4) and statement(i) and constructor_safe and unique(receiver) and path and path.startswith('/') and '{}' not in path and safe_tail
        if safe:
            bindings[receiver] = (path, i, scope_end(i))
        else:
            gaps.append({'status': 'unresolved', 'reason': 'sse-endpoint-or-receiver-unresolved', 'start': offset(tokens[i][1])})
    for i, word in enumerate(words):
        if word == 'EventSource' and i not in constructors and (
                words[i+1:i+2] == ['('] or words[i-1:i] == ['(']):
            gaps.append({'status': 'unresolved', 'reason': 'sse-construction-unresolved', 'start': offset(tokens[i][1])})
        if word != 'addEventListener' or i < 2 or words[i-1] not in ('.', '?.'):
            continue
        if dynamic(i-2):
            continue
        receiver = words[i-2]
        # Only a complete bare identifier may resolve against local bindings. Property
        # suffixes, escaped/private names and invocation wrappers are never that binding.
        previous = words[i-3] if i >= 3 else ''
        contiguous = i >= 3 and tokens[i-3][2] == tokens[i-2][1]
        direct = (receiver in bindings and words[i-1] == '.' and previous not in ('.', '?.', '#', 'new')
                  and not (contiguous and (previous[-1:].isalnum() or previous == '\\'))
                  and words[i+1:i+2] == ['('])
        if not direct:
            # Plain unrelated DOM identifiers remain outside the SSE recognizer.
            if receiver in bindings or receiver in (')', ']') or previous in ('.', '?.', '#', 'new', 'as', 'satisfies') or not re.fullmatch(r'[A-Za-z_$][\w$]*', receiver) or words[i-1] == '?.' or contiguous:
                gaps.append({'status': 'unresolved', 'reason': 'sse-receiver-expression-unresolved', 'start': offset(tokens[i-2][1])})
            continue
        event = string(words[i+2]) if i + 2 < len(words) else None
        if not event or words[i+3:i+4] != [',']:
            gaps.append({'status': 'unresolved', 'reason': 'sse-event-name-unresolved', 'start': offset(tokens[i-2][1])});continue
        path, binding_start, binding_end = bindings[receiver]
        if not binding_start < i-2 < binding_end:
            gaps.append({'status': 'unresolved', 'reason': 'sse-receiver-outside-binding-scope', 'start': offset(tokens[i-2][1])});continue
        end = offset(tokens[i+3][2])
        edges.append(_engineering_edge('consumes', 'file:' + locator, 'event:sse:' + path + '#' + event,
                     0, end, text[:tokens[i+3][2]], transport='sse', endpoint=path,
                     receiver=receiver, event=event))
    for i, word in enumerate(words):
        if word != '[' or i == 0:
            continue
        close = pairs[i]
        if words[close+1:close+2] not in (['('], ['?.']):
            continue
        if dynamic(i):
            continue
        if words[i-1] in bindings or (words[i-1] == '?.' and i > 1 and words[i-2] in bindings) or words[i+1:close] in (["'addEventListener'"], ['"addEventListener"']):
            gaps.append({'status': 'unresolved', 'reason': 'sse-computed-listener-unresolved', 'start': offset(tokens[i-1][1])})
    return edges, gaps
