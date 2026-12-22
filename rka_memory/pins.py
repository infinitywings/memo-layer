"""Tests the user pinned (docs/E5.md): what in them may attest a record.

A pin is the user's typed act. It names the project's test files and test
configuration by content hash and keeps the content. The outcome check then
runs the pinned content, whatever the agent left on disk, and a failing
test's name and string literals, read here from the pinned content, are the
only words of the check's output that count as the user's. Pure: no file is
read here.
"""

from __future__ import annotations

import ast
import re
from typing import Any, Mapping

from rka_memory.domain import QUOTE_CHARS, collapse

LITERAL_CHARS = (8, 200)
MAX_LITERALS = 8
PREFIX = "The user's test "
# pytest's short summary (`-rfE`): one line per failed or errored test.
_REPORTED = re.compile(r"^(?:FAILED|ERROR) (\S+?\.py)::(\S+?)(?:\[.*\])?(?: - (.*))?$", re.MULTILINE)


def sentence(name: str, path: str, literal: str | None = None) -> str:
    base = f"{PREFIX}{name} ({path}) failed"
    return collapse(f'{base}: "{literal}"' if literal else base)


def reported(said: str) -> str:
    """A `sentence` as a line under a header that has already said whose test it is and that it failed."""
    test, failed, literal = said.removeprefix(PREFIX).partition(") failed")
    return f"{test}){literal}" if failed else said


def _literals(fn: ast.AST) -> list[str]:
    """The plain string literals a test holds, as its failure may print them.
    A piece of an f-string is not one: the rest of it is made at run time."""
    made = {id(part) for node in ast.walk(fn) if isinstance(node, ast.JoinedStr) for part in ast.walk(node)}
    doc = ast.get_docstring(fn, clean=False)  # type: ignore[arg-type]
    out: list[str] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in made and node.value != doc:
            text = collapse(node.value)
            if LITERAL_CHARS[0] <= len(text) <= LITERAL_CHARS[1] and text not in out:
                out.append(text)
    return out[:MAX_LITERALS]


def tests_in(source: str) -> dict[str, list[str]]:
    """Each test of a Python test file, named as pytest names it after the
    file (`test_x`, `TestCalc::test_x`), with its string literals. A class
    holds tests when pytest collects it: its name starts with `Test`, or it
    is a unittest case, by a base named `...TestCase` or by a base in this
    file that is one (E6 found tablib's `XLSTests(BaseTestCase)`)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    out: dict[str, list[str]] = {}
    cases: set[str] = set()

    def base_name(node: ast.expr) -> str:
        return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")

    def collected(cls: ast.ClassDef) -> bool:
        if cls.name.startswith("Test") or any(base_name(b).endswith("TestCase") or base_name(b) in cases for b in cls.bases):
            cases.add(cls.name)
            return True
        return False

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                out[prefix + node.name] = _literals(node)
            elif isinstance(node, ast.ClassDef) and collected(node):
                visit(node.body, f"{prefix}{node.name}::")

    visit(tree.body, "")
    return out


def sentences(pin: Mapping[str, Any]) -> frozenset[str]:
    """Every sentence the pin lets a failing check say in the user's name."""
    out = set()
    for path, tests in (pin.get("tests") or {}).items():
        for name, literals in tests.items():
            out.add(sentence(name, path))
            out.update(sentence(name, path, literal) for literal in literals)
    return frozenset(s for s in out if QUOTE_CHARS[0] <= len(s) <= QUOTE_CHARS[1])


def failed(output: str, pin: Mapping[str, Any]) -> list[str]:
    """One sentence per pinned test the output reports failed, with the first
    of that test's literals its own summary line holds as the failure's
    message. The code under test runs in the test process and can print a
    summary line of its own, so this is no proof that the test failed. What
    it can make appear is bounded all the same: the name of a pinned test,
    with one of that test's own literals."""
    allowed = sentences(pin)
    out: list[str] = []
    for match in _REPORTED.finditer(output):
        path, name, message = match.group(1), match.group(2), collapse(match.group(3) or "")
        literals = (pin.get("tests") or {}).get(path, {}).get(name)
        if literals is None:
            continue
        said = sentence(name, path, next((lit for lit in literals if lit in message), None))
        if said not in allowed:
            said = sentence(name, path)
        if said in allowed and said not in out:
            out.append(said)
    return out


def doubt(run: Mapping[str, Any], pin: Mapping[str, Any], project: str) -> str | None:
    """Why pytest's own report of a run that ended with 0 (`checks.RUN_PINNED`)
    does not show that the pinned tests ran, or None. Pytest decides what in a
    pinned file is a test, and the user's pinned configuration may deselect
    some, so what is asked is: was each pinned test file read, did every test
    pytest took from them end, and did none fail. A run over parallel workers
    says which tests they took and not which files they read, so there the
    first question is whether any test was taken. A skip is no failure when a
    pinned file or an installed package asked for it; one raised in the
    project's other code is the code under test excusing itself."""
    files, ended = pin.get("files") or {}, run["ended"]

    def own(place: str) -> bool:
        """A file of the project the user did not pin, by its place in the
        copy, or, where a package is installed in editable mode, in the
        project itself, which may also hold the environment."""
        rel = place.removeprefix(project.rstrip("/") + "/")
        installed = place.startswith("/") and "/site-packages/" in place
        return not installed and not rel.startswith("/") and rel not in files

    def some(names: list[str]) -> str:
        return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")

    if run["config"] and run["config"].startswith("/"):
        return f"pytest took its configuration from outside the project: {run['config']}"
    unread = [path for path in sorted(pin.get("tests") or {}) if path not in run["read"]]
    if unread and not run.get("parallel"):
        return f"pytest did not read {some(unread)}"
    if not run["taken"]:
        return "pytest took no test"
    if left := [test for test in dict.fromkeys(run["taken"]) if test not in ended]:
        return f"these tests did not run: {some(left)}"
    if bad := [test for test, how in ended.items() if how == "failed"]:
        return f"these tests failed: {some(bad)}"
    if excused := [test for test, place in run["skipped_at"].items() if own(place)]:
        return f"code that is not pinned ({run['skipped_at'][excused[0]]}) skipped {some(excused)}"
    return None
