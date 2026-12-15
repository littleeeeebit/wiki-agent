"""Static Python metrics. Never import or execute the repository under inspection."""

import ast
from collections import Counter, defaultdict

LIMITS = {"max_cc": 20, "max_nesting": 5}
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
CONTROL = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.Match)


def decisions(node):
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    if isinstance(node, ast.comprehension):
        return 1 + len(node.ifs)
    if isinstance(node, ast.match_case):
        return int(node.guard is not None or not isinstance(node.pattern, ast.MatchAs) or node.pattern.pattern is not None)
    return int(isinstance(node, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.Assert)))


def module_name(rel):
    return rel[:-3].replace("/", ".").removesuffix(".__init__")


def package(directory, paths):
    """Highest contiguous package directory, or empty for a script."""
    root = ""
    while directory and f"{directory}/__init__.py" in paths:
        root = directory
        directory = directory.rpartition("/")[0]
    return root


def module_index(paths):
    """Keep script siblings local. Only packages and known source roots expose qualified names."""
    names, aliases, roots = {}, {}, {}
    for path in paths:
        name = module_name(path)
        top, _, tail = path.partition("/")
        directory, _, filename = path.rpartition("/")
        root = package(directory, paths)
        roots[path] = root or directory
        if root or not tail or f"{top}/__init__.py" in paths or top in ("tool", "src"):
            names[name] = path
        candidates = set()
        if top in ("tool", "src") and tail:
            candidates.add(module_name(tail))
        if "/" in root:
            container = root.rpartition("/")[0]
            candidates.add(module_name(path.removeprefix(container + "/")))
        for alias in candidates:
            aliases[alias] = None if alias in aliases else path
        if directory and not root:
            names[directory, filename[:-3]] = path
    return {k: v for k, v in aliases.items() if v} | names, roots


def imports(node, rel, index):
    """Resolve imported modules, falling back to the owner of imported symbols."""
    directory = rel.rpartition("/")[0]

    def resolve(name):
        return index.get((directory, name)) or index.get(name)

    if isinstance(node, ast.Import):
        for alias in node.names:
            yield resolve(alias.name), alias.name
        return
    prefix = node.module or ""
    if node.level:
        parent = rel.split("/")[:-node.level]
        prefix = ".".join(filter(None, [*parent, prefix]))
    targets = set()
    for alias in node.names:
        child = f"{prefix}.{alias.name}".lstrip(".")
        target = resolve(child) or resolve(prefix)
        targets.add((target, target or (prefix if node.module else child)))
    yield from targets


class Module:
    def __init__(self, rel, index, roots):
        self.rel = rel
        self.index = index
        self.roots = roots
        self.names = Counter()
        self.functions = {}
        self.edges = set()
        self.deferred = Counter()

    def dependency(self, node, function):
        relative = isinstance(node, ast.ImportFrom) and node.level
        for target, name in imports(node, self.rel, self.index):
            if target:
                self.edges.add(target)
            if function and (relative or target and self.roots[target] == self.roots[self.rel]):
                self.deferred[f"{function} -> {target or name}"] += 1

    def walk(self, node, scope, function=None, depth=0, owner=None):
        if isinstance(node, (*FUNCTION, ast.ClassDef)):
            name = f"{scope}.{node.name}" if scope else f"{self.rel}::{node.name}"
            self.names[name] += 1
            scope = name if self.names[name] == 1 else f"{name}#{self.names[name]}"
            depth = 0
            function = None
            if isinstance(node, FUNCTION):
                function = scope
                owner = function
                self.functions[function] = {"cc": 1, "nesting": 0}
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self.dependency(node, owner)
        if function:
            metric = self.functions[function]
            metric["cc"] += decisions(node)
            depth += isinstance(node, CONTROL)
            metric["nesting"] = max(metric["nesting"], depth)
        for child in ast.iter_child_nodes(node):
            # An elif shares the column of its if. An explicit else containing an if does not.
            sibling = isinstance(node, ast.If) and isinstance(child, ast.If) and child.col_offset == node.col_offset
            self.walk(child, scope, function, depth - sibling, owner)


def cycle_edges(graph):
    """Kosaraju in two iterative passes. Freeze every edge internal to an SCC."""
    reverse = defaultdict(set)
    order = []
    seen = set()
    for root in graph:
        stack = [(root, False)]
        while stack:
            source, done = stack.pop()
            if done:
                order.append(source)
            elif source not in seen:
                seen.add(source)
                stack.append((source, True))
                for target in graph[source]:
                    reverse[target].add(source)
                    stack.append((target, False))
    result = {}
    for root in reversed(order):
        if root not in seen:
            continue
        component = set()
        pending = [root]
        while pending:
            source = pending.pop()
            if source in seen:
                seen.remove(source)
                component.add(source)
                pending.extend(reverse[source])
        for source in component:
            if targets := graph[source] & component:
                result[source] = sorted(targets)
    return result


def analyze(files):
    index, roots = module_index(files)
    graph, functions, deferred = {}, {}, {}
    for rel, source in files.items():
        module = Module(rel, index, roots)
        try:
            tree = ast.parse(source, filename=rel)
        except SyntaxError as exc:
            raise ValueError(f"{rel}:{exc.lineno}: {exc.msg}") from exc
        module.walk(tree, "")
        graph[rel] = module.edges
        functions.update(module.functions)
        deferred.update(module.deferred)
    return {"complexity": functions, "cycles": cycle_edges(graph), "deferred_imports": deferred}


def violations(metrics, limits):
    complexity = {}
    for key, pair in metrics["complexity"].items():
        excess = {k: value for k, value in pair.items() if value > limits["max_" + k]}
        if excess:
            complexity[key] = excess
    return {**metrics, "complexity": complexity}
