"""Each case is a small program, a change to it, and the functions that the change can affect."""

import textwrap

import pytest

from seatrial.changes import impact

APP = """
from settings import LIMIT, helper as h
import registry

TABLE = {"a": h}
READY = registry.build(LIMIT)

def twice(f):
    def run(*args):
        return f(f(*args))
    return run

def add(x, y=1):
    "Adds."
    return x + y

@twice
def step(x):
    return add(x)

def capped(x):
    return min(x, LIMIT)

def ready():
    return READY

class Base:
    size = 3
    def area(self):
        return self.size ** 2

class Square(Base):
    def name(self):
        return "square"
"""
SETTINGS = "LIMIT = 10\ndef helper():\n    return 1\n"
REGISTRY = "def build(n):\n    return list(range(n))\n"
FILES = {"app.py": APP, "settings.py": SETTINGS, "registry.py": REGISTRY}
EVERY = {
    "app.py::twice", "app.py::add", "app.py::step", "app.py::capped", "app.py::ready", "app.py::Base.area",
    "app.py::Square.name", "settings.py::helper", "registry.py::build",
}  # fmt: skip


def affected(path, before, after, files=FILES):
    """The functions that `impact` reports for replacing some text in one file."""
    old, new = files[path], files[path].replace(textwrap.dedent(before), textwrap.dedent(after), 1)
    assert old != new, "the change did not change anything"
    change = impact({path: old}, {path: new}, {**files, path: new}.items())
    return change.everything or {function for function in EVERY if change.hits(function)}


@pytest.mark.parametrize(
    ("path", "before", "after", "expected"),
    [
        pytest.param("app.py", "x + y", "x - y", {"app.py::add"}, id="function body"),
        pytest.param("app.py", "Adds.", "Adds numbers.", set(), id="docstring"),
        pytest.param("app.py", "return x + y", "return x + y  # sum", set(), id="comment"),
        pytest.param("app.py", "y=1", "y=2", {"app.py::add"}, id="default argument"),
        pytest.param("app.py", "f(f(*args))", "f(*args)", {"app.py::twice", "app.py::step"}, id="decorator"),
        pytest.param("app.py", "size = 3", "size = 4", {"app.py::Base.area"}, id="class attribute"),
        pytest.param("settings.py", "return 1", "return 2", {"settings.py::helper"}, id="function in a table"),
        pytest.param("settings.py", "10", "20", {"app.py::capped", "app.py::ready"}, id="constant in another file"),
        pytest.param("registry.py", "range(n)", "range(1, n)", {"registry.py::build", "app.py::ready"}, id="import"),
        pytest.param("app.py", "class Square(Base):", "class Square:", {"app.py::Square.name"}, id="base class"),
        pytest.param(
            "app.py", "class Square(Base):\n", "class Square(Base):\n    def area(self):\n        return 0\n",
            {"app.py::Base.area"}, id="new method that overrides one",
        ),
        pytest.param("app.py", "def ready", "def unrelated():\n    pass\n\ndef ready", set(), id="new function"),
    ],
)  # fmt: skip
def test_affected_functions(path, before, after, expected):
    assert affected(path, before, after) == expected


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        pytest.param(
            "app.py", "import registry\n", "import registry\nregistry.build(1)\n", id="new import-time effect"
        ),
        pytest.param("app.py", "def ready(", "def ready(:", id="syntax error"),
        pytest.param("app.py", "def area(self)", "def __init_subclass__(cls)", id="runs when a class is created"),
    ],
)
def test_runs_everything_when_unsure(path, before, after):
    assert isinstance(affected(path, before, after), str)


def test_other_files():
    assert impact({"data.json": "1"}, {"data.json": "2"}, []).everything
    assert impact({"pkg/conftest.py": ""}, {"pkg/conftest.py": "x = 1"}, []).everything
    docs = impact({"README.md": "a", "docs/conf.py": "a = 1"}, {"README.md": "b", "docs/conf.py": "a = 2"}, [])
    assert docs.everything == "" and not docs.functions and not docs.classes


def test_a_file_that_the_tests_never_import_cannot_affect_them():
    old, new = {"tool.py": "print(1)"}, {"tool.py": "print(2)"}
    assert impact(old, new, new.items()).everything
    assert not impact(old, new, new.items(), loaded={"app.py"}).everything


def test_a_name_imported_under_another_name_is_followed():
    files = {"a.py": "X = 1\n", "b.py": "from a import X as Y\nZ = Y + 1\ndef f():\n    return Z\n"}
    new = {"a.py": "X = 2\n"}
    change = impact({"a.py": files["a.py"]}, new, {**files, **new}.items())
    assert change.hits("b.py::f")


def test_a_deleted_function_affects_the_tests_that_ran_it():
    change = impact({"a.py": "def f(): pass\ndef g(): pass\n"}, {"a.py": "def g(): pass\n"}, [])
    assert change.hits("a.py::f") and not change.hits("a.py::g")


def test_a_condition_counts_as_part_of_what_it_defines():
    old = "import sys\nif sys.version_info > (3, 12):\n    def f(): return 1\nelse:\n    def f(): return 2\n"
    new = old.replace("(3, 12)", "(3, 13)")
    assert impact({"a.py": old}, {"a.py": new}, [("a.py", new)]).hits("a.py::f")
