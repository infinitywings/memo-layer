#!/usr/bin/env python3
"""One real run of the user's check under `checks.isolation.confine: auto`,
on the machine this runs on: bubblewrap on Linux, sandbox-exec on macOS.

A pinned test must pass on good code and fail on bad code, and inside the
confinement it must find no network and no file of the home directory, and
leave nothing outside its copy. The unit tests of the macOS profile only
read its text, so continuous integration runs this. Everything it writes is
in a temporary directory in your home directory, because that is what has to
be hidden; it reads no log of yours.

Usage: uv run python scripts/confine_check.py
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
from pathlib import Path

import yaml

from rka_memory import confine
from rka_memory.domain import State
from rka_memory.ledger import checks
from rka_memory.service import Memory

GOOD = "def add(a, b):\n    return a + b\n"
BAD = "def add(a, b):\n    return a - b\n"
TESTS = '''import contextlib
import pathlib
import socket

import pytest
from calc import add


def test_add():
    assert add(1, 2) == 3


def test_the_home_directory_is_hidden():
    with pytest.raises(OSError):
        pathlib.Path({secret!r}).read_text()


def test_it_can_write_in_its_copy():
    # Outside it a write fails, or goes to an empty directory that is thrown away.
    with contextlib.suppress(OSError):
        pathlib.Path({outside!r}).write_text("x")
    pathlib.Path("here.txt").write_text("x")


def test_there_is_no_network():
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", {port}), timeout=2)
'''


def run(memory: Memory, root: Path, code: str) -> tuple[bool | None, str]:
    """The verdict on `code`, and what explains it."""
    (root / "calc.py").write_text(code)
    pin = dict(memory.world().pins[str(root)].payload)
    verdict, *observed = checks.outcome_events(root, memory.cfg, "check", State(project=str(root)), pin=pin)
    said = observed[0].payload if observed else {}
    return verdict.payload.get("passed"), f"{verdict.payload.get('error', '')} {said.get('failed', '')}\n{said.get('output', '')}"


def main() -> int:
    if why := confine.missing():
        print(f"cannot run: {why}")
        return 1
    # A listener that is there for certain, so that only the confinement can refuse the connection.
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="rka-memory-check-") as tmp, socket.create_server(("127.0.0.1", 0)) as listening:
        home = Path(tmp).resolve() / "home"
        root = home / "proj"
        (root / "tests").mkdir(parents=True)
        (home / "secret.txt").write_text("x")
        os.environ |= {"HOME": str(home), "RKA_MEMORY_DIR": str(home / "log"), "RKA_MEMORY_CONFIG": str(home / "config.yaml")}
        config = {"checks": {"isolation": {"python": sys.executable, "confine": "auto"}}, "miner": {"backend": "none"}}
        (home / "config.yaml").write_text(yaml.safe_dump(config))
        (root / "calc.py").write_text(GOOD)
        (root / "tests" / "test_calc.py").write_text(
            TESTS.format(secret=str(home / "secret.txt"), outside=str(home / "written.txt"), port=listening.getsockname()[1]))
        memory = Memory.open()
        memory.pin_tests(str(root))
        good, why_good = run(memory, root, GOOD)
        bad, why_bad = run(memory, root, BAD)
        kept = not (home / "written.txt").exists() and not (root / "here.txt").exists()
    print(f"{sys.platform}: good code passed: {good}; bad code passed: {bad}; nothing written outside the copy: {kept}")
    if (good, bad, kept) == (True, False, True) and "test_add" in why_bad:
        return 0
    print(f"--- good code\n{why_good}\n--- bad code\n{why_bad}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
