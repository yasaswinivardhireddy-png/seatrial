"""Works out which functions a change can affect.

A trace says which functions each test ran, so a changed function leads straight to its tests. The
rest of this file is about code that runs on import, before any test: constants, decorators, base
classes. Python looks all of that up by name, so a changed name can only reach a test through code
that mentions it: as `NAME` in the same file, or as `module.NAME` or `import NAME` in a file that
also mentions the module. When a change cannot be explained that way, every test runs.
"""

from __future__ import annotations

import ast
import contextlib
import re
import subprocess
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

NOT_CODE = (
    "*.md", "*.rst", "*.txt", "doc/*", "docs/*", "LICENSE*",
    ".github/*", ".gitignore", ".gitattributes", ".editorconfig", ".pre-commit-config.yaml",
)  # fmt: skip
CLASS_HOOKS = {"__init_subclass__", "__set_name__", "__prepare__", "__mro_entries__"}
FIXTURE = {"fixture", ".fixture"}
BLOCKS = (ast.If, ast.Try, ast.With, ast.For, ast.While)


@dataclass
class Piece:
    """A function, or a name bound on import. Mentions are `name` or, if looked up in an object, `.name`."""

    code: tuple[ast.AST, ...]  # what makes it different from another version
    body: set[str] = field(default_factory=set)  # mentioned when it is called
    setup: set[str] = field(default_factory=set)  # mentioned when it is defined
    calls: set[str] = field(default_factory=set)  # the part of `setup` that may be executed then
    imported: bool = False


@dataclass
class Module:
    functions: dict[str, Piece] = field(default_factory=dict)
    names: dict[str, Piece] = field(default_factory=dict)
    effects: list[ast.AST] = field(default_factory=list)  # statements that run on import and bind no name
    stars: set[str] = field(default_factory=set)  # modules of which it imports everything
    words: set[str] = field(default_factory=set)


@dataclass
class Impact:
    everything: str = ""  # why every test has to run, or empty
    functions: set[str] = field(default_factory=set)  # path::qualname
    classes: set[str] = field(default_factory=set)  # path::Class, with all of its methods

    def hits(self, function: str) -> bool:
        return bool(self.everything) or function in self.functions or function.rpartition(".")[0] in self.classes


class Names:
    """Changed names, and where they can be seen."""

    def __init__(self) -> None:
        self.inside: defaultdict[str, set[str]] = defaultdict(set)  # by file
        self.through: defaultdict[str, set[str]] = defaultdict(set)  # the modules that have a `.name`
        self.members: set[str] = set()  # `.name` of attributes and methods, which any code with an object can use

    def add(self, path: str, name: str) -> None:
        """Takes a qualified name. The name of a class member is the part after the class."""
        simple = last(name)
        self.inside[path].add(simple)
        if "." in name:
            self.members.add(f".{simple}")
        else:
            self.through[f".{simple}"].add(module_name(path))

    def pass_on(self, path: str, module: Module) -> None:
        """`from module import *` gives a file the names of another one."""
        for name, modules in list(self.through.items()):
            if not modules.isdisjoint(module.stars):
                self.add(path, name[1:])

    def seen_by(self, path: str, module: Module, mentioned: set[str]) -> bool:
        return (
            not mentioned.isdisjoint(self.inside[path])
            or not mentioned.isdisjoint(self.members)
            or any(not self.through[name].isdisjoint(module.words) for name in mentioned & self.through.keys())
        )

    def all(self) -> set[str]:
        return {name for names in self.inside.values() for name in names}

    def __len__(self) -> int:
        return sum(map(len, self.inside.values()))


def last(name: str) -> str:
    return name.rpartition(".")[2]


def module_name(path: str) -> str:
    parts = path.removesuffix(".py").split("/")
    return parts[-2] if parts[-1] == "__init__" and len(parts) > 1 else parts[-1]


def text(nodes: Iterable[ast.AST]) -> list[str]:
    return [ast.dump(node) for node in nodes]  # without line numbers, so moved code is still the same code


def mentions(*nodes: ast.AST) -> set[str]:
    found = set()
    for node in nodes:
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                found.add(child.id)
            elif isinstance(child, ast.Attribute):
                found.add(f".{child.attr}")
            elif isinstance(child, ast.Constant) and isinstance(child.value, str) and child.value.isidentifier():
                found.add(f".{child.value}")  # getattr(module, "name")
    return found


def calls(*nodes: ast.AST) -> set[str]:
    """What may be executed on import: a table of functions runs none of them, a call might run any."""
    return {name for n in nodes if any(isinstance(c, ast.Call) for c in ast.walk(n)) for name in mentions(n)}


def is_text(node: ast.stmt) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)


def parse(source: str) -> Module:
    module = Module(words=set(re.findall(r"\w+", source)))
    _read(module, ast.parse(source).body, "")
    return module


def _read(module: Module, body: list[ast.stmt], scope: str) -> None:
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            code = ast.Module([n for n in node.body if not is_text(n)], [])
            defaults = [d for d in [*node.args.defaults, *node.args.kw_defaults] if d]
            _add(
                module.functions,
                scope + node.name,
                Piece(
                    (code, node.args, *node.decorator_list),
                    body=mentions(code),
                    setup=mentions(*node.decorator_list, *defaults),
                    calls=mentions(*node.decorator_list) | calls(*defaults),
                ),
            )
        elif isinstance(node, ast.ClassDef):
            hooks = [*node.decorator_list, *(k.value for k in node.keywords)]
            header = Piece(
                (*node.bases, *hooks),
                setup=mentions(*node.bases, *hooks),
                calls=mentions(*hooks) | calls(*node.bases),
            )
            _add(module.names, scope + node.name, header)
            _read(module, node.body, f"{scope}{node.name}.")
        elif isinstance(node, BLOCKS):
            _read_block(module, node, scope)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                source = [ast.ImportFrom(node.module, [alias], node.level)] if isinstance(node, ast.ImportFrom) else []
                if alias.name == "*":
                    module.effects += source
                    module.stars.add(last(getattr(node, "module", None) or ""))
                else:
                    name = alias.asname or alias.name.partition(".")[0]
                    origin = {f".{alias.name}"} if source else set()
                    _add(module.names, scope + name, Piece((*source, alias), setup=origin, imported=True))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = [node.value] if node.value else []
            if ".__doc__" in mentions(*targets) or "__doc__" in mentions(*targets):
                continue
            for name in mentions(*targets):
                piece = Piece((node,), setup=mentions(*value), calls=calls(*value))
                _add(module.names, scope + name.removeprefix("."), piece)
        elif not isinstance(node, ast.Pass) and not is_text(node):
            module.effects.append(node)


def _read_block(module: Module, node: ast.stmt, scope: str) -> None:
    """`if`, `try` and so on: the condition counts as part of everything defined inside."""
    guard = [n for n in ast.iter_child_nodes(node) if isinstance(n, (ast.expr, ast.withitem))]
    inner = Module()
    for body in (getattr(node, "body", []), getattr(node, "orelse", []), getattr(node, "finalbody", [])):
        _read(inner, body, scope)
    for handler in getattr(node, "handlers", []):
        _read(inner, handler.body, scope)
    for kind, pieces in ((module.functions, inner.functions), (module.names, inner.names)):
        for name, piece in pieces.items():
            _add(kind, name, piece)
            _add(kind, name, Piece(tuple(guard), setup=mentions(*guard), calls=calls(*guard)))
    if inner.effects:
        module.effects += [*guard, *inner.effects]


def _add(pieces: dict[str, Piece], name: str, new: Piece) -> None:
    """Merges repeated definitions: overloads, property setters, version-dependent branches."""
    if name in pieces:
        old = pieces[name]
        code, imported = old.code + new.code, old.imported and new.imported
        new = Piece(code, old.body | new.body, old.setup | new.setup, old.calls | new.calls, imported)
    pieces[name] = new


def impact(
    old: Mapping[str, str],
    new: Mapping[str, str],
    tree: Iterable[tuple[str, str]],
    loaded: set[str] | None = None,
) -> Impact:
    """What the difference between `old` and `new` can affect.

    Both map changed paths to source text, `tree` yields every Python file of the new version, and
    `loaded` lists the files that the traced run had imported.
    """
    result = Impact()
    names = Names()  # these may now mean something else
    executed = Names()  # calling these may now do something else

    for path in sorted(old.keys() | new.keys()):
        if any(fnmatch(path, pattern) for pattern in NOT_CODE):
            continue
        if not path.endswith(".py"):
            return Impact(everything=f"{path} is not Python")
        if path.rpartition("/")[2] == "conftest.py":
            return Impact(everything=f"{path} configures every test")
        if loaded is not None and path in old and path not in loaded:
            continue
        try:
            before, after = parse(old.get(path, "")), parse(new.get(path, ""))
        except SyntaxError:
            return Impact(everything=f"{path} does not parse")
        if path in old and path in new and text(before.effects) != text(after.effects):
            return Impact(everything=f"{path} changed a statement that runs on import")

        changed = []
        for name in _differences(before.functions, after.functions):
            owner, _, simple = name.rpartition(".")
            if simple in CLASS_HOOKS or simple.startswith("pytest_"):
                return Impact(everything=f"{path} changed {name}, which no code has to mention")
            piece = after.functions.get(name)
            if piece and not FIXTURE.isdisjoint(piece.setup):  # tests can use a fixture without mentioning it
                if "arg='autouse'" in "".join(text(piece.code)):
                    return Impact(everything=f"{path} changed {name}, a fixture that tests use by default")
                result.functions |= {f"{path}::{function}" for function in after.functions}
            if name in before.functions:
                result.functions.add(f"{path}::{name}")
                for part in filter(None, (name, owner)):
                    executed.add(path, part)
            else:
                changed.append(name)
        for name in changed + _differences(before.names, after.names):
            # A new method or attribute is a change to its class: library code may use it without mentioning it.
            for part in filter(None, (name, name.rpartition(".")[0])):
                names.add(path, part)
                result.classes.add(f"{path}::{part}")

    if names or executed:
        # What the traced run did not import cannot pass anything on to a test: examples, scripts, documentation.
        in_use = {path: source for path, source in tree if loaded is None or path in loaded or path in new}
        _spread(result, names, executed, in_use)
    return result


def _differences(before: Mapping[str, Piece], after: Mapping[str, Piece]) -> list[str]:
    def same(name: str) -> bool:
        return name in before and name in after and text(before[name].code) == text(after[name].code)

    return [name for name in before.keys() | after.keys() if not same(name)]


def _spread(result: Impact, names: Names, executed: Names, unread: dict[str, str]) -> None:
    """Follows changed names through import-time code, then to every function that mentions them."""
    modules: dict[str, Module] = {}
    size = -1
    while size != (size := len(names) + len(executed) + len(result.functions)):
        mention = re.compile(rf"import \*|\b(?:{'|'.join(map(re.escape, names.all() | executed.all()))})\b")
        for path in [path for path, source in unread.items() if mention.search(source)]:
            with contextlib.suppress(SyntaxError):
                modules[path] = parse(unread.pop(path))
        for path, module in modules.items():
            names.pass_on(path, module)
            executed.pass_on(path, module)
            for name, piece in module.names.items():
                if names.seen_by(path, module, piece.setup) or executed.seen_by(path, module, piece.calls):
                    names.add(path, name)
                    result.classes.add(f"{path}::{name}")
                elif piece.imported and executed.seen_by(path, module, piece.setup):
                    executed.add(path, name)  # it may have another name here
            for name, piece in module.functions.items():
                if names.seen_by(path, module, piece.setup) or executed.seen_by(path, module, piece.calls):
                    result.functions.add(f"{path}::{name}")
                    executed.add(path, name)

    for path, module in modules.items():
        marked = "pytestmark" in names.inside[path]  # pytest applies it to every test in the file
        for name, piece in module.functions.items():
            if marked or names.seen_by(path, module, piece.body):
                result.functions.add(f"{path}::{name}")


def changed_files(root: Path, base: str, target: str | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """Old and new text of the files that differ between two commits, or between one and the working tree."""
    commits = [base] if target is None else [base, target]
    paths = _git(root, "diff", "--name-only", "--no-renames", "-z", *commits, "--").split("\0")
    if target is None:
        paths += _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    old, new = {}, {}
    for path in filter(None, paths):
        before = _show(root, base, path)
        after = _show(root, target, path) if target else _read_text(root / path)
        if before is not None:
            old[path] = before
        if after is not None:
            new[path] = after
    return old, new


def python_files(root: Path) -> Iterable[tuple[str, str]]:
    listed = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py")
    for path in filter(None, listed.split("\0")):
        source = _read_text(root / path)
        if source is not None:
            yield path, source


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    return done.stdout.decode("utf-8", "replace")


def _show(root: Path, commit: str, path: str) -> str | None:
    done = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{path}"], capture_output=True)
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
