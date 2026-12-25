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

def total(shapes):
    return sum(shape.area() for shape in shapes)
"""
SETTINGS = "LIMIT = 10\ndef helper():\n    return 1\n"
REGISTRY = "def build(n):\n    return list(range(n))\n"
FILES = {"app.py": APP, "settings.py": SETTINGS, "registry.py": REGISTRY}
EVERY = {
    "app.py::twice", "app.py::add", "app.py::step", "app.py::capped", "app.py::ready", "app.py::Base.area",
    "app.py::Square.name", "app.py::total", "settings.py::helper", "registry.py::build",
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
        pytest.param(
            "app.py", "size = 3", "size = 4", {"app.py::Base.area", "app.py::Square.name"}, id="class attribute"
        ),
        pytest.param("settings.py", "return 1", "return 2", {"settings.py::helper"}, id="function in a table"),
        pytest.param("settings.py", "10", "20", {"app.py::capped", "app.py::ready"}, id="constant in another file"),
        pytest.param("registry.py", "range(n)", "range(1, n)", {"registry.py::build", "app.py::ready"}, id="import"),
        pytest.param("app.py", "class Square(Base):", "class Square:", {"app.py::Square.name"}, id="base class"),
        pytest.param(
            "app.py", "class Square(Base):\n", "class Square(Base):\n    def area(self):\n        return 0\n",
            {"app.py::Square.name", "app.py::total"}, id="new method that overrides one",
        ),
        pytest.param("app.py", "import registry\n", "import registry\nimport os\n", set(), id="new import"),
        pytest.param("app.py", "class Base:", "step.__doc__ = 'Steps.'\n\nclass Base:", set(), id="docstring by hand"),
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
        pytest.param("app.py", "def ready(", "def pytest_generate_tests(m): pass\n\ndef ready(", id="pytest hook"),
        pytest.param(
            "app.py",
            "def ready(",
            "@fixture(autouse=True)\ndef clean(): pass\n\ndef ready(",
            id="fixture for every test",
        ),
    ],
)
def test_runs_everything_when_unsure(path, before, after):
    assert isinstance(affected(path, before, after), str)


def test_what_pytest_uses_by_itself():
    """No code mentions a mark or a new fixture, but the tests in the file depend on them."""
    old = "import pytest\nfrom app import FAST\npytestmark = pytest.mark.skipif(FAST)\ndef test_a(db): pass\n"
    mark = impact({"test_a.py": old}, {"test_a.py": old.replace("skipif(FAST)", "slow")}, [("test_a.py", old)])
    assert mark.hits("test_a.py::test_a") and not mark.everything
    constant = impact(
        {"app.py": "FAST = 0\n"}, {"app.py": "FAST = 1\n"}, [("app.py", "FAST = 1\n"), ("test_a.py", old)]
    )
    assert constant.hits("test_a.py::test_a")
    fixture = old + "@pytest.fixture\ndef db(): return 1\n"
    assert impact({"test_a.py": old}, {"test_a.py": fixture}, [("test_a.py", fixture)]).hits("test_a.py::test_a")


def test_other_files():
    assert impact({"data.json": "1"}, {"data.json": "2"}, []).everything
    assert impact({"pkg/conftest.py": ""}, {"pkg/conftest.py": "x = 1"}, []).everything
    docs = impact({"README.md": "a", "docs/conf.py": "a = 1"}, {"README.md": "b", "docs/conf.py": "a = 2"}, [])
    assert docs.everything == "" and not docs.functions and not docs.classes


def test_a_file_that_the_tests_never_import_cannot_affect_them():
    old, new = {"tool.py": "print(1)"}, {"tool.py": "print(2)"}
    assert impact(old, new, new.items()).everything
    assert not impact(old, new, new.items(), loaded={"app.py"}).everything


def test_a_script_that_the_tests_never_import_passes_nothing_on():
    files = {
        "app.py": "def load():\n    return 1\n",
        "example.py": "import app\nDATA = app.load()\n",
        "other.py": "def f():\n    import example\n    return example.DATA\n",
    }
    new = {"app.py": "def load():\n    return 2\n"}
    tree = {**files, **new}
    assert impact({"app.py": files["app.py"]}, new, tree.items()).hits("other.py::f")
    assert not impact({"app.py": files["app.py"]}, new, tree.items(), loaded={"app.py", "other.py"}).hits("other.py::f")


def test_a_name_is_seen_through_the_modules_that_pass_it_on():
    files = {
        "pkg/__init__.py": "from pkg.parts import *\n",
        "pkg/parts/__init__.py": "from .rules import *\n",
        "pkg/parts/rules.py": "LIMIT = 1\n",
        "user.py": "import pkg\ndef f():\n    return pkg.LIMIT\n",
        "stranger.py": "import other\ndef f():\n    return other.LIMIT\n",
    }
    new = {"pkg/parts/rules.py": "LIMIT = 2\n"}
    change = impact({"pkg/parts/rules.py": "LIMIT = 1\n"}, new, {**files, **new}.items())
    assert change.hits("user.py::f") and not change.hits("stranger.py::f")


def test_a_name_imported_under_another_name_is_followed():
    files = {"a.py": "X = 1\n", "b.py": "from a import X as Y\nZ = Y + 1\ndef f():\n    return Z\n"}
    new = {"a.py": "X = 2\n"}
    change = impact({"a.py": files["a.py"]}, new, {**files, **new}.items())
    assert change.hits("b.py::f")


def test_names_belong_to_their_file():
    """Two files use `LIMIT`, but only one of them gets it from the file that changed."""
    files = {
        "a.py": "LIMIT = 1\ndef f():\n    return LIMIT\n",
        "b.py": "LIMIT = 5\ndef f():\n    return LIMIT\n",
        "c.py": "import a\ndef f():\n    return a.LIMIT\n",
        "d.py": "from a import LIMIT\ndef f():\n    return LIMIT\n",
    }
    new = {"a.py": files["a.py"].replace("1", "2")}
    change = impact({"a.py": files["a.py"]}, new, {**files, **new}.items())
    assert [path for path in files if change.hits(f"{path}::f")] == ["a.py", "c.py", "d.py"]


def test_a_deleted_function_affects_the_tests_that_ran_it():
    change = impact({"a.py": "def f(): pass\ndef g(): pass\n"}, {"a.py": "def g(): pass\n"}, [])
    assert change.hits("a.py::f") and not change.hits("a.py::g")


def test_a_condition_counts_as_part_of_what_it_defines():
    old = "import sys\nif sys.version_info > (3, 12):\n    def f(): return 1\nelse:\n    def f(): return 2\n"
    new = old.replace("(3, 12)", "(3, 13)")
    assert impact({"a.py": old}, {"a.py": new}, [("a.py", new)]).hits("a.py::f")
