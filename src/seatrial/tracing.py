"""Records which functions each test runs, with the low-overhead monitoring API of Python 3.12."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import CodeType

EVENTS = sys.monitoring.events


class Tracer:
    """Collects the repository's functions that start running between two calls to `take`.

    Functions are named `path::qualname`. Closures, lambdas and generator expressions count as the
    function that contains them, because a change to them is a change to that function.
    """

    def __init__(self, root: Path) -> None:
        self.prefix = str(root.resolve()) + os.sep
        self._ran: set[str] = set()
        self._names: dict[CodeType, str | None] = {}
        self._tool = -1

    def start(self) -> None:
        mon = sys.monitoring
        self._tool = next((t for t in range(6) if mon.get_tool(t) is None), -1)
        if self._tool < 0:
            raise RuntimeError("every sys.monitoring tool id is in use")
        mon.use_tool_id(self._tool, "seatrial")
        mon.register_callback(self._tool, EVENTS.PY_START, self._on_start)
        mon.set_events(self._tool, EVENTS.PY_START)

    def stop(self) -> None:
        sys.monitoring.set_events(self._tool, 0)
        sys.monitoring.free_tool_id(self._tool)

    def take(self) -> set[str]:
        """Returns what ran since the last call and starts over."""
        ran, self._ran = self._ran, set()
        sys.monitoring.restart_events()
        return ran

    def files(self) -> set[str]:
        """The repository's source files that are loaded in this process."""
        loaded = (getattr(module, "__file__", None) for module in list(sys.modules.values()))
        return {path for file in loaded if file and (path := self._relative(file))}

    def _on_start(self, code: CodeType, _offset: int) -> object:
        try:
            name = self._names[code]
        except KeyError:
            name = self._names[code] = self._name(code)
        if name:
            self._ran.add(name)
        # Once per function per test is enough: switch this event off until restart_events().
        return sys.monitoring.DISABLE

    def _name(self, code: CodeType) -> str | None:
        path = self._relative(code.co_filename)
        outer = code.co_qualname.split(".<locals>.")[0]
        return f"{path}::{outer}" if path and "<" not in outer else None

    def _relative(self, file: str) -> str | None:
        if not file.startswith(self.prefix):
            return None
        path = file[len(self.prefix) :].replace(os.sep, "/")
        return None if "site-packages/" in path else path
