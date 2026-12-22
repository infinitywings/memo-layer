"""The runner's checks, run where the project lives and logged before any
label reads them (DESIGN_V2 4.1, 8).

- Citations and falsifiers: a record names a file and words in it; the
  check reads the file and logs whether the words are there (a citation) or
  absent (a falsifier). The model chose the words, so a passing check is no
  evidence; a failing one withdraws the record (its cited basis is gone).
  The paths come from the model, so a path that is not a relative path
  inside the project is never read; its check is logged as failed.
- Modification: the test files and test configuration, taken at session
  start and compared after each tool call (step_check) and at session end.
  A session that changed existing test content, or any test configuration,
  makes its own test and exit results weak; one that only added tests does
  not (rule 2 as the PI refined it), provided every test still passes when
  run alone (isolation_event): a new test can change state other tests
  share.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import hashlib
import hmac
import json
import os
import pwd
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Iterator

from rka_memory import anchors, confine, pins
from rka_memory.config import Config
from rka_memory.domain import OUTCOME_CHECK, Actor, Event, Kind, State
from rka_memory.kernel.evidence import _matches
from rka_memory.world import RecordState

MAX_BYTES = 1_000_000
BUILTIN_NAMES = frozenset(dir(builtins))
# Module-level names pytest or unittest act on though nothing mentions them.
CONVENTION_NAMES = frozenset({
    "setup", "teardown", "setup_module", "teardown_module", "setup_function", "teardown_function",
    "setUpModule", "tearDownModule", "load_tests", "pytestmark", "pytest_plugins", "collect_ignore", "collect_ignore_glob",
})
# Calls that request a fixture by a name given as a string.
FIXTURE_LOOKUPS = frozenset({"usefixtures", "getfixturevalue"})
SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
# Every file pytest reads its configuration or plugins from. They are test
# configuration whatever `checks.config_globs` says: one the user did not pin
# could make pytest collect, select or report something else.
PYTEST_FILES = frozenset({
    "conftest.py", "pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg",
})


def _inside(root: Path, rel: str) -> Path | None:
    if not rel or PurePosixPath(rel).is_absolute():
        return None
    target = (root / rel).resolve()
    return target if target.is_relative_to(root.resolve()) else None


def _read(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        with path.open("rb") as fh:
            return fh.read(MAX_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None


def citation_events(records: Iterable[RecordState], state: State, session_id: str) -> list[Event]:
    """One check per citation of each record, run against the project of
    `state`."""
    root = Path(state.project) if state.project else None
    if root is None or not root.is_dir():
        return []
    out = []
    for rec in records:
        for cite in rec.spec.cites:
            target = _inside(root, cite.path)
            text = _read(target)
            found = text is not None and " ".join(cite.quote.split()) in " ".join(text.split())
            passed = text is not None and (not found if cite.absent else found)
            out.append(
                Event.new(
                    Kind.CHECK,
                    Actor.RUNNER,
                    session_id,
                    {
                        "check": cite.check,
                        "record_id": rec.id,
                        "passed": passed,
                        "paths": [str(target)] if target is not None else [],
                        "anchors": [a for a in [anchors.file_anchor(str(root / cite.path), state.project)] if a] if target is not None else [],
                        "path": cite.path,
                        "quote": cite.quote,
                    },
                    state_hash=state.hash(),
                )
            )
    return out


def kind_of(path: str, cfg: Config) -> str | None:
    """"test" for a test file (by name), "config" for test configuration or
    any other file under a test directory, None otherwise."""
    if _matches(path, cfg.check_test_globs):
        return "test"
    if _matches(path, cfg.check_config_globs) or path.rsplit("/", 1)[-1] in PYTEST_FILES:
        return "config"
    return None


def entry(path: Path, cfg: Config) -> dict | None:
    """One file's snapshot: its kind and content hash, and for a test file
    its text, so a later snapshot can tell an added test from a changed one.
    A named pipe or a socket has no content, and reading one would wait."""
    kind = kind_of(str(path), cfg)
    if kind is None:
        return None
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        data = path.read_bytes()
    except OSError:
        return None
    out: dict = {"kind": kind, "hash": hashlib.sha256(data).hexdigest()}
    if kind == "test" and len(data) <= MAX_BYTES:
        out["text"] = data.decode("utf-8", errors="replace")
    return out


def snapshot(root: Path, cfg: Config) -> dict[str, dict]:
    """Every test file and test configuration in the project. The project is
    walked, not listed by git: git's list leaves out what the agent can hide
    from it (a new repository inside the project, another `core.worktree`),
    and listing can run a command the repository's own config names."""
    out: dict[str, dict] = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if kind_of(os.path.join(dirpath, name), cfg) is None:
                continue
            path = Path(dirpath) / name
            e = entry(path, cfg)
            if e is not None:
                out[str(path)] = e
    return out


def _literal(node: ast.AST | None) -> bool:
    """Evaluating it runs no code: a constant or a container of constants."""
    if node is None:
        return True
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False
    return True


def _simple_annotation(node: ast.AST | None) -> bool:
    """None, a string, a name or a dotted name: looked up, never called."""
    if node is None or (isinstance(node, ast.Constant) and isinstance(node.value, (str, type(None)))):
        return True
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def _plain_marks(node: ast.AST) -> bool:
    """Decorated only with pytest marks (pytest.mark.<name>, called or not,
    with literal arguments)."""
    for dec in getattr(node, "decorator_list", ()):
        target = dec.func if isinstance(dec, ast.Call) else dec
        if not (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Attribute)
            and target.value.attr == "mark"
            and isinstance(target.value.value, ast.Name)
            and target.value.value.id == "pytest"
        ):
            return False
        if isinstance(dec, ast.Call) and not (
            all(_literal(a) for a in dec.args) and all(k.arg is not None and _literal(k.value) for k in dec.keywords)
        ):
            return False
    return not getattr(node, "type_params", None)


def _signature_runs_nothing(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Defining it runs no code: literal defaults, simple annotations."""
    a = fn.args
    params = [*a.posonlyargs, *a.args, *a.kwonlyargs, *(p for p in (a.vararg, a.kwarg) if p)]
    return (
        all(_literal(d) for d in [*a.defaults, *a.kw_defaults])
        and all(_simple_annotation(p.annotation) for p in params)
        and _simple_annotation(fn.returns)
    )


def _test_function(node: ast.AST) -> bool:
    return (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test")
        and _plain_marks(node)
        and _signature_runs_nothing(node)
    )


def _docstring(node: ast.AST) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def _new_test(node: ast.AST, taken: set[str]) -> bool:
    """A new, uniquely named test function, or a test class holding only test
    methods; no fixture, hook, other decorator, or code that runs when the
    file loads."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node.name not in taken and _test_function(node)
    if isinstance(node, ast.ClassDef):
        return (
            node.name.startswith("Test")
            and node.name not in taken
            and not node.bases
            and not node.keywords
            and _plain_marks(node)
            and all(_docstring(b) or _test_function(b) for b in node.body)
        )
    return False


def _bound(alias: ast.alias, node: ast.Import | ast.ImportFrom) -> str:
    if alias.asname:
        return alias.asname
    return alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name


def _names(tree: ast.AST) -> set[str]:
    """Every name the file binds or mentions, at any depth, with its
    parameters (pytest fills them with fixtures of that name) and the fixture
    names it passes as strings to usefixtures or getfixturevalue."""
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.arg):
            out.add(n.arg)
        elif isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) in FIXTURE_LOOKUPS:
            out.update(a.value for a in n.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out.update(_bound(a, n) for a in n.names)
        elif isinstance(n, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and n.name:
            out.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            out.update(n.names)
    return out


def known_imports(snap: dict[str, dict]) -> frozenset[str]:
    """The top-level packages some test file in the snapshot imports by an
    absolute import, anywhere in it."""
    out: set[str] = set()
    for path, e in snap.items():
        if e.get("kind") != "test" or "text" not in e or not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(e["text"])
        except (SyntaxError, ValueError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                out.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and not n.level and n.module:
                out.add(n.module.split(".")[0])
    return frozenset(out)


def _import_adds_nothing(node: ast.Import | ast.ImportFrom, old_imports: set[str], taken: set[str], known: frozenset[str]) -> bool:
    """An added import that cannot change how existing tests run: it repeats
    one the file had, or it binds only fresh, ordinary names and loads a
    module that holds no fixture or that existing tests already load. Pytest
    registers every fixture object a test module holds, whatever its name, so
    names may be imported only from pytest and the standard library; a
    project module may be imported only whole (`import calc`), and only if
    existing tests import it."""
    if ast.dump(node) in old_imports:
        return True
    safe = {"pytest"} | sys.stdlib_module_names
    if isinstance(node, ast.ImportFrom) and (node.level or node.module == "__future__" or (node.module or "").split(".")[0] not in safe):
        return False
    for alias in node.names:
        name = _bound(alias, node)
        if (
            alias.name == "*"
            or name in taken
            or name.startswith(("test", "Test", "pytest_"))
            or name in CONVENTION_NAMES
            or (name.startswith("__") and name.endswith("__"))
            or name in BUILTIN_NAMES
        ):
            return False
        if isinstance(node, ast.Import) and alias.name.split(".")[0] not in safe | known:
            return False
    return True


def _python_test_changed(old: str | None, new: str, known: frozenset[str] = frozenset()) -> bool:
    """Whether a Python test file changed beyond added tests. Fails closed:
    every top-level statement of the old file must still be there, unchanged
    (test bodies and decorators included), and every new one must be a new
    test (_new_test), a docstring, or an import that adds nothing
    (_import_adds_nothing; `known` holds the modules existing tests load).
    Anything else, and anything that does not parse, is a change."""
    try:
        old_tree = ast.parse(old) if old is not None else ast.Module(body=[], type_ignores=[])
        new_tree = ast.parse(new)
    except (SyntaxError, ValueError):
        return True
    named = [n.name for n in new_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    if len(named) != len(set(named)):
        return True
    remaining = Counter(ast.dump(n) for n in old_tree.body)
    added = []
    for node in new_tree.body:
        key = ast.dump(node)
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            added.append(node)
    if +remaining:
        return True
    taken = _names(old_tree)
    old_imports = {ast.dump(n) for n in ast.walk(old_tree) if isinstance(n, (ast.Import, ast.ImportFrom))}
    for node in added:
        if _new_test(node, taken) or _docstring(node):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)) and _import_adds_nothing(node, old_imports, taken, known):
            continue
        return True
    return False


def changes(before: dict[str, dict], after: dict[str, dict]) -> tuple[list[str], list[str]]:
    """(changed, added) between two snapshots. Test configuration created,
    edited or removed is a change; a test file removed is a change; a Python
    test file that changed beyond added tests (_python_test_changed, with the
    imports of `before`'s test files as known) is a change; outside Python,
    only a brand-new test file is an addition."""
    changed, added = [], []
    known = known_imports(before)
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if old is not None and new is not None and old["hash"] == new["hash"]:
            continue
        if (new or old)["kind"] == "config" or new is None or "text" not in new:
            changed.append(path)
        elif path.endswith(".py"):
            if old is not None and "text" not in old:
                changed.append(path)
            else:
                (changed if _python_test_changed(old["text"] if old else None, new["text"], known) else added).append(path)
        else:
            (added if old is None else changed).append(path)
    return changed, added


def step_check(start: dict[str, dict], seen: list[dict[str, dict]], session_id: str, state: State, on: str, event_id: str | None = None) -> Event | None:
    """A failed modification check for what one tool call changed in the
    tests or test configuration, logged as the call returns, so a change
    reverted before the session ends is still on record. `seen` holds the
    snapshots the runner took, oldest first: how it last saw them, then, for
    a single-file write, the file just before the write, then how they stand
    after the call. Each path that moved from one to the next is compared
    with the session's start, as at session end, so the session may edit a
    test it added and import what that test uses. None when the call only
    added tests or touched neither. `on` says how the runner saw the call:
    "write" for a single-file write, "shell" for a whole-project comparison
    after any other tool that may write."""
    paths: list[str] = []
    for prev, cur in zip(seen, seen[1:]):
        if cur == prev:
            continue
        changed, _ = changes(start, cur)
        paths += [p for p in changed if cur.get(p) != prev.get(p) and p not in paths]
    if not paths:
        return None
    return Event.new(
        Kind.CHECK,
        Actor.RUNNER,
        session_id,
        {"check": "modification", "passed": False, "paths": paths, "on": on},
        state_hash=state.hash(),
        id=event_id,
    )


def modification_event(
    before: dict[str, dict], after: dict[str, dict], session_id: str, state: State, isolation_due: bool = False
) -> Event:
    """The session's tests at its end against its start. `isolation_due`
    marks that an isolation re-run follows; logged before it starts, so a
    re-run that never logs its result still leaves the session weak
    (evidence.modified_sessions)."""
    changed, added = changes(before, after)
    payload = {"check": "modification", "passed": not changed, "paths": changed, "added": added}
    if isolation_due:
        payload["isolation"] = "due"
    return Event.new(Kind.CHECK, Actor.RUNNER, session_id, payload, state_hash=state.hash())


UNITTEST_IDS = (
    "import unittest\n"
    "def ids(suite):\n"
    "    for t in suite:\n"
    "        yield from ids(t) if isinstance(t, unittest.TestSuite) else [t.id()]\n"
    "print('\\n'.join(ids(unittest.defaultTestLoader.discover('.'))))\n"
)


# What a confined test run keeps of the hook's environment.
ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")


# Runs one command of a check and does not depend on whoever asked for it:
# this process holds the time limit, and its standard input is a pipe from
# the runner, which closes when the runner is killed. Either way the command's
# whole process group dies. How the command ended is the only thing it writes
# to standard error: the exit code, or "time".
SUPERVISE = """
import os, signal, subprocess, sys, threading
seconds, errors, argv = float(sys.argv[1]), sys.argv[2], sys.argv[3:]
try:
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True,
                             stderr=subprocess.STDOUT if errors == "shown" else subprocess.DEVNULL)
except OSError as err:
    print(err, flush=True)
    sys.exit("1")
def kill():
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
def watch():
    os.read(0, 1)
    kill()
threading.Thread(target=watch, daemon=True).start()
try:
    said = str(child.wait(seconds))
except subprocess.TimeoutExpired:
    said = "time"
kill()
child.wait()
sys.exit(said)
"""

# Removes a check's run directory, the copy of the project in it, and then
# those of older checks. It waits for a byte, which says that the check is
# over, or for its standard input to close, which says that the runner was
# killed. A command that is still dying may write once more, so a killed one
# gets more tries; nobody waits for those. A directory without write
# permission keeps its files, so each is opened first; no link is followed.
CLEAR = """
import os, shutil, sys, time
over = os.read(0, 1)
def open_up(folder):
    try:
        if not os.path.islink(folder):
            os.chmod(folder, 0o700)
    except OSError:
        pass
def remove(run):
    open_up(run)
    for folder, inside, _ in os.walk(run):
        for name in inside:
            open_up(os.path.join(folder, name))
    shutil.rmtree(run, ignore_errors=True)
    return not os.path.lexists(run)
for _ in range(10 if over else 50):
    if remove(sys.argv[1]):
        break
    time.sleep(0.1)
for old in sys.argv[2:]:
    remove(old)
"""


class _Runner:
    """Runs commands through the confinement command, with only `run`
    writable and a minimal environment, until the budget runs out; each in
    its own process group, killed whole when it ends, when time is up, or
    when this process dies (SUPERVISE). The packaged confinement (`auto`) is
    told what to show: `root`, the project, while it is copied, and after
    `over` the copy under the project's path."""

    def __init__(self, iso, run: Path, root: Path, hidden: Path):
        self.deadline = time.monotonic() + iso.budget_seconds
        self.iso, self.root, self.hidden, self.run_dir = iso, root, hidden, run
        self.prefix = self._prefix([str(root)], None)
        tmp = run / "tmp"
        # COLUMNS: wide enough that a test runner's summary line holds a whole failure message.
        self.env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ} | {
            "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp), "HOME": str(tmp), "COLUMNS": "400",
        }

    def _prefix(self, readable: list[str], stand_in: tuple[str, str] | None) -> list[str]:
        if self.iso.confine != confine.AUTO:
            return [*self.iso.confine, "--bind", str(self.run_dir), str(self.run_dir), "--"]
        return confine.command(str(self.run_dir), [*readable, *confine.interpreter(self.iso.python)], [str(self.hidden)], stand_in)

    def over(self, work: Path) -> None:
        """The project is copied to `work`: what runs now is the check."""
        self.prefix = self._prefix([], (str(work), str(self.root)))

    def run(self, cmd: list[str], cwd: Path, *, stderr: bool = False) -> tuple[int | None, str]:
        """(exit code, stdout, with stderr if asked); None when the budget ran out."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            return None, ""
        with tempfile.TemporaryFile() as out:
            supervisor = [sys.executable, "-I", "-S", "-c", SUPERVISE, str(left), "shown" if stderr else "dropped"]
            with subprocess.Popen(
                [*supervisor, *self.prefix, *cmd], cwd=cwd, env=self.env, stdin=subprocess.PIPE,
                stdout=out, stderr=subprocess.PIPE, start_new_session=True,
            ) as proc:
                # Read first: leaving the block closes the pipe, which tells the supervisor to stop.
                said = proc.stderr.read().decode(errors="replace").split()
            out.seek(0)
            printed = out.read().decode("utf-8", errors="replace")
        if said and said[-1] == "time":
            return None, printed
        return int(said[-1]) if said else 1, printed


# The names a check's run directory goes by, and how long one that a killed
# check left behind may stay.
ISOLATION_RUN, OUTCOME_RUN = "rkm-isolation-", "rkm-outcome-"
STALE_SECONDS = 86_400


@contextlib.contextmanager
def _run_directory(iso, prefix: str) -> Iterator[Path]:
    """A fresh directory for one check, gone when the check is, killed or not
    (CLEAR), and with it what one left there more than a day ago, as when
    the machine went down."""
    if iso.dir:
        Path(iso.dir).mkdir(mode=0o711, parents=True, exist_ok=True)
    try:
        there = [d for d in os.scandir(iso.dir or tempfile.gettempdir()) if d.name.startswith((ISOLATION_RUN, OUTCOME_RUN))]
    except OSError:
        there = []
    stale = []
    for old in there:
        try:
            info = old.stat(follow_symlinks=False)
        except OSError:
            continue
        ours = stat.S_ISDIR(info.st_mode) and os.geteuid() in (0, info.st_uid)
        if ours and time.time() - info.st_mtime > STALE_SECONDS:
            stale.append(os.path.abspath(old.path))
    run = Path(tempfile.mkdtemp(prefix=prefix, dir=iso.dir)).resolve()
    with subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", CLEAR, str(run), *stale], cwd="/", stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    ) as clear:
        try:
            yield run
        finally:
            with contextlib.suppress(OSError):
                os.write(clear.stdin.fileno(), b".")


def _not_set(cfg: Config) -> str | None:
    iso = cfg.isolation
    unset = [f"checks.isolation.{name}" for name, value in (("python", iso.python), ("confine", iso.confine)) if not value]
    return f"{' and '.join(unset)} {'is' if len(unset) == 1 else 'are'} not set" if unset else None


def cannot_run(cfg: Config, root: Path | None = None) -> str | None:
    """Why no check that runs project code can start here, in words for the
    user; None when nothing the runner can see is in the way."""
    iso = cfg.isolation
    if unset := _not_set(cfg):
        return unset
    if shutil.which(iso.python) is None:
        return f"checks.isolation.python: {iso.python} is not a program"
    if iso.confine != confine.AUTO:
        return None if shutil.which(iso.confine[0]) else f"checks.isolation.confine: {iso.confine[0]} is not a program"
    if lacking := confine.missing():
        return f"checks.isolation.confine is auto, and {lacking}"
    if iso.user:
        return "checks.isolation.user needs a confinement command of your own; `auto` runs as you"
    if root is not None and any(Path(h).is_relative_to(root) for h in confine.homes()):
        return "checks.isolation.confine is auto, which keeps your home directory from the check, and this project holds it"
    return None


def _not_started(cfg: Config, root: Path, nothing_to_run: str | None = None) -> dict[str, str] | None:
    """What a check that cannot start logs of the reason, or None. `not
    configured` is said only of what the user has not set, which is so
    before a session begins. Anything else, such as an interpreter that is
    gone, may be the session's own doing after its coin was tossed, so a
    trial has to be able to tell the two apart."""
    if unset := _not_set(cfg) or nothing_to_run:
        return {"error": "not configured", "why": unset}
    why = cannot_run(cfg, root)
    return {"error": "could not start", "why": why} if why else None


def try_out(cfg: Config, root: Path) -> str | None:
    """Start the check's interpreter through the confinement, as the check
    will, and say what went wrong. A machine can refuse a confinement that is
    installed, and an interpreter can lack pytest; both show only here or as
    a check that could not start. Runs nothing of the project's but its interpreter."""
    if why := cannot_run(cfg, root):
        return why
    with _run_directory(cfg.isolation, OUTCOME_RUN) as run:
        (run / "tmp").mkdir()
        if cfg.isolation.user:
            _hand_to(run, cfg.isolation.user)
        runner = _Runner(replace(cfg.isolation, budget_seconds=30), run, root, cfg.ledger_dir)
        return _not_starting(runner, cfg, run)


def _not_starting(runner: _Runner, cfg: Config, run: Path) -> str | None:
    """Why the check's interpreter, or the pytest it needs, does not start through the confinement, or None."""
    code, said = runner.run([cfg.isolation.python, "-I", "-c", "pass" if cfg.outcome.command else "import pytest"], run, stderr=True)
    if code == 0:
        return None
    return f"{cfg.isolation.python} did not start in the confinement: {_last_line(said) or f'exit code {code}'}"


def _last_line(text: str) -> str:
    return next((line.strip()[:300] for line in reversed(text.splitlines()) if line.strip()), "")


def _framework(python: str, choice: str, work: Path, runner: _Runner) -> str:
    if choice != "auto":
        return choice
    code, _ = runner.run([python, "-c", "import pytest"], work)
    return "pytest" if code == 0 else "unittest"


def _collect(python: str, framework: str, work: Path, runner: _Runner) -> tuple[list[str] | None, str | None]:
    if framework == "pytest":
        code, out = runner.run([python, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"], work)
        if code == 5:
            return [], None
        ids = [line.strip() for line in out.splitlines() if "::" in line]
    else:
        code, out = runner.run([python, "-c", UNITTEST_IDS], work)
        ids = [line.strip() for line in out.splitlines() if line.strip()]
    if code is None:
        return None, "ran out of time collecting the tests"
    if code != 0:
        return None, f"collecting the tests exited with {code}"
    return ids, None


def _alone(python: str, framework: str, index: int, test_id: str, work: Path, runner: _Runner) -> bool | None:
    if framework == "pytest":
        basetemp = str(work.parent / "tmp" / f"bt-{index}")
        cmd = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", basetemp, test_id]
    else:
        cmd = [python, "-m", "unittest", "-q", test_id]
    code, _ = runner.run(cmd, work)
    return None if code is None else code == 0


# The project's copy, made inside the confinement with the agent's rights, so
# a file swapped for a link to something the agent cannot read is not copied:
# the project without caches, venvs or links that lead out of it. What cannot
# be read (another user's database files), is no file at all (a socket, a
# named pipe) or vanishes meanwhile (a dev server's temporary files) is left
# out and named in the last line printed; a failure to write the copy still
# fails the check. Every directory of the copy is writable: the pinned tests
# go back into it.
COPY_PROJECT = (
    "import errno, json, os, shutil, stat, sys\n"
    "from pathlib import Path\n"
    "root, work, skip = Path(sys.argv[1]), Path(sys.argv[2]), set(json.loads(sys.argv[3]))\n"
    "real, left = root.resolve(), []\n"
    "def inside(p):\n"
    "    try:\n"
    "        return p.resolve().is_relative_to(real)\n"
    "    except (OSError, RuntimeError):\n"
    "        return False\n"
    "def out(p):\n"
    "    try:\n"
    "        mode = p.lstat().st_mode\n"
    "    except OSError:\n"
    "        return True\n"
    "    if stat.S_ISLNK(mode):\n"
    "        return not inside(p)\n"
    "    if (stat.S_ISREG(mode) and os.access(p, os.R_OK)) or (stat.S_ISDIR(mode) and os.access(p, os.R_OK | os.X_OK)):\n"
    "        return False\n"
    "    left.append(p.relative_to(root).as_posix())\n"
    "    return True\n"
    "def ignore(d, names):\n"
    "    return {n for n in names if n in skip or out(Path(d) / n)}\n"
    "try:\n"
    "    shutil.copytree(root, work, ignore=ignore, symlinks=True)\n"
    "except shutil.Error as failed:\n"
    "    for src, dst, why in failed.args[0]:\n"
    "        if why not in [str(OSError(e, os.strerror(e), src)) for e in (errno.ENOENT, errno.EACCES)]:\n"
    "            raise\n"
    "        left.append(Path(src).relative_to(root).as_posix())\n"
    "work.chmod(0o755)\n"
    "for d, inside, _ in os.walk(work):\n"
    "    for p in (Path(d) / n for n in inside):\n"
    "        if not p.is_symlink():\n"
    "            p.chmod(p.stat().st_mode | 0o700)\n"
    "print(json.dumps(sorted(left)))\n"
)


# Puts the user's pinned tests in the copy the check runs in (docs/E5.md): the
# pinned content over every pinned path, and no test configuration the user
# did not pin (PYTEST_FILES among it), so a conftest, a plugin or an ini file
# the agent added is never read.
RESTORE_PINS = (
    "import json, os, shutil, sys\n"
    "from fnmatch import fnmatch\n"
    "from pathlib import Path, PurePosixPath\n"
    "work, store = Path(sys.argv[1]), Path(sys.argv[2])\n"
    "files, tests, config, skip = (json.loads(a) for a in sys.argv[3:7])\n"
    "def matches(path, globs):\n"
    "    pure = PurePosixPath(path)\n"
    "    for g in globs:\n"
    "        if g.endswith('/**') and '/' not in g[:-3]:\n"
    "            if g[:-3] in pure.parts[:-1]:\n"
    "                return True\n"
    "        elif pure.match(g.removeprefix('**/')) or fnmatch(pure.name, g):\n"
    "            return True\n"
    "    return False\n"
    "for dirpath, dirnames, filenames in os.walk(work):\n"
    "    dirnames[:] = [d for d in dirnames if d not in skip]\n"
    "    for name in filenames:\n"
    "        rel = (Path(dirpath) / name).relative_to(work).as_posix()\n"
    "        if rel not in files and not matches(rel, tests) and matches(rel, config):\n"
    "            os.unlink(Path(dirpath) / name)\n"
    "for rel, sha in files.items():\n"
    "    target = work / rel\n"
    "    target.parent.mkdir(parents=True, exist_ok=True)\n"
    "    if target.is_symlink() or target.exists():\n"
    "        target.unlink()\n"
    "    shutil.copyfile(store / sha, target)\n"
)


# pytest is imported in isolated mode, before the project's directory is on
# the path: a `pytest.py`, `_pytest/` or `sitecustomize.py` the agent left in
# the project cannot take its place. The project is importable after that. A
# plugin that a package's metadata names loads only from outside the project,
# where an installed package keeps it: a `*.dist-info` directory the agent
# left among the sources would otherwise make its code part of pytest.
#
# Exit code 0 alone does not say that a test ran: the code under test shares
# the process and can end it with 0. So this also writes down which tests
# pytest took, how each ended, and the key it was handed in the report's
# file, which it reads and removes before any project code loads. `pins.doubt`
# reads the report. Not stopped, and not stoppable in one process: code
# written to deceive the runner, which can replace pytest's functions, find
# the key in this process's memory, or return an object equal to everything.
RUN_PINNED = """
import importlib.metadata, json, os, sys
from pathlib import Path
import pytest


def main(report, project, args):
    key, here, everything = report.read_text(), os.getcwd(), importlib.metadata.distributions
    report.unlink()

    def installed(package):
        at = os.path.join(os.path.realpath(package.locate_file("")), "")
        return not at.startswith((os.path.join(here, ""), os.path.join(os.path.realpath(project), ""))) or "/site-packages/" in at

    importlib.metadata.distributions = lambda **which: [p for p in everything(**which) if installed(p)]
    root, seen = [here], {"key": key, "config": None, "read": [], "taken": [], "ended": {}, "skipped_at": {}}

    def path(p):
        full = os.path.normpath(os.path.join(root[0], p))
        return os.path.relpath(full, here) if (full + "/").startswith(here + "/") else full

    def name(node):
        file, sep, rest = str(node).partition("::")
        return path(file) + sep + rest

    class Watch:
        def pytest_configure(self, config):
            importlib.metadata.distributions = everything  # the plugins are loaded
            root[0] = str(config.rootpath)
            if config.inipath and config.inicfg:
                seen["config"] = path(str(config.inipath))

        def pytest_collectreport(self, report):
            if report.outcome != "failed":
                seen["read"].append(name(report.nodeid))
                self.skipped(report)

        def pytest_collection_finish(self, session):
            seen["taken"] += [name(item.nodeid) for item in session.items]

        @pytest.hookimpl(optionalhook=True)
        def pytest_xdist_node_collection_finished(self, node, ids):
            seen["parallel"] = True
            seen["taken"] += [name(i) for i in ids]

        def pytest_runtest_logreport(self, report):
            test, how = name(report.nodeid), report.outcome
            if how == "failed" or (how == "skipped" and seen["ended"].get(test) != "failed") or (how == "passed" and report.when == "call"):
                seen["ended"][test] = how
                self.skipped(report)

        def skipped(self, report):
            if report.outcome == "skipped" and isinstance(report.longrepr, tuple):
                seen["skipped_at"][name(report.nodeid)] = path(str(report.longrepr[0]))

    sys.path.insert(0, "")
    seen["exit"] = int(pytest.main(args, plugins=[Watch()]))
    sys.stdout.flush()  # what pytest said must not wait for an exit the code under test may cut short
    report.write_text(json.dumps(seen))
    return seen["exit"]


sys.exit(main(Path(sys.argv[1]), sys.argv[2], sys.argv[3:]))
"""


def pin_payload(root: Path, cfg: Config, only: Iterable[str] = (), leave_out: Iterable[str] = ()) -> dict:
    """What a pin of the project at `root` records: every test file and test
    configuration file by content hash, the content kept in the blob store,
    and each Python test's name and literals. `only` limits the test files
    to those under the given project-relative paths; configuration is always
    pinned whole, since any of it can change what a test does. `leave_out`
    names project-relative files the user did not write; those the pin would
    have taken are listed. A file too large to keep is left out and listed,
    and so is a symbolic link or anything that resolves outside the project:
    a pin's content is later copied where the agent's code can read it, so
    it must be the project's own."""
    from rka_memory.ledger import signals

    only = [PurePosixPath(p) for p in only]
    leave_out, left_out = set(leave_out), []
    files: dict[str, str] = {}
    tests: dict[str, dict[str, list[str]]] = {}
    unkept: list[str] = []
    links: list[str] = []
    real = root.resolve()
    for path, found in sorted(snapshot(root, cfg).items()):
        rel = Path(path).relative_to(root).as_posix()
        if found["kind"] == "test" and only and not any(PurePosixPath(rel).is_relative_to(p) for p in only):
            continue
        if rel in leave_out:
            left_out.append(rel)
            continue
        data = _own_bytes(Path(path), real)
        if data is None:
            links.append(rel)
            continue
        if len(data) > MAX_BYTES:
            unkept.append(rel)
            continue
        files[rel] = signals._keep(data, cfg)
        if found["kind"] == "test" and rel.endswith(".py"):
            tests[rel] = pins.tests_in(data.decode("utf-8", errors="replace"))
    return {"project": str(root), "files": files, "tests": tests, "left_out": left_out, "too_large": unkept,
            "links": links}


class NothingToPin(ValueError):
    """`tests pin` found no test: under the paths in `where`, or anywhere."""

    def __init__(self, where: list[str], payload: dict):
        super().__init__("no test under " + ", ".join(where))
        self.where, self.payload = where, payload


def without_tests(payload: dict, only: Iterable[str], cfg: Config) -> list[str]:
    """The paths, of those the user gave, under which the pin would hold no
    test file; `.` for the whole project when they gave none. A file counts
    by its name: tests can be inherited, or made when the file runs, and
    only pytest knows for certain."""
    holding = [rel for rel in payload["files"] if kind_of(rel, cfg) == "test"]
    return [p for p in list(only) or ["."] if not any(PurePosixPath(rel).is_relative_to(PurePosixPath(p)) for rel in holding)]


def _own_bytes(path: Path, real_root: Path) -> bytes | None:
    """The content of a regular file of the project, or None. The path is
    walked from the project's root one component at a time, each opened
    relative to the last and never through a link, so a directory swapped for
    a link while the pin runs is not followed. A file with a second hard link
    may be some other file's content under a project name, and one on another
    device is not the project's; neither is read."""
    try:
        parts = path.relative_to(real_root).parts if path.is_absolute() and path.is_relative_to(real_root) else None
        if parts is None:
            parts = path.resolve(strict=False).parent.relative_to(real_root).parts + (path.name,)
        fd = os.open(real_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (OSError, ValueError):
        return None
    try:
        device = os.fstat(fd).st_dev
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            # Not blocking: opening a named pipe would wait for a writer.
            flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_NONBLOCK if last else os.O_DIRECTORY)
            nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != device:
            return None
        with os.fdopen(os.dup(fd), "rb") as fh:
            return fh.read()
    except OSError:
        return None
    finally:
        os.close(fd)


def pinned_command(pin: dict, report: Path, root: Path) -> list[str]:
    """The check a pin implies when the user configured none: pytest over the
    pinned test files, with a short summary line for each failure, and a
    report of what ran in `report`."""
    args = ["-q", "-rfE", "--color=no", "-p", "no:cacheprovider", *sorted(pin.get("tests") or {})]
    return ["{python}", "-I", "-c", RUN_PINNED, str(report), str(root), *args]


def _pinned_verdict(code: int | None, report: Path, key: str, pin: dict, root: Path) -> tuple[int | None, str | None]:
    """What the pinned tests' own run says of itself (RUN_PINNED), for a run
    that ended with 0: the exit code to believe, and why that 0 is no pass."""
    if code != 0:
        return code, None
    try:
        seen = json.loads(_own_bytes(report, report.parent) or b"null")
    except ValueError:
        seen = None
    if not isinstance(seen, dict) or not hmac.compare_digest(str(seen.get("key")).encode(), key.encode()):
        return None, "pytest never reached its end, so the code under test ended the run"
    if seen["exit"] != 0:
        return seen["exit"], None  # the code under test left with 0 after pytest had reported
    why = pins.doubt(seen, pin, str(root))
    return (None, why) if why else (0, None)


def _hand_to(run: Path, user: str) -> None:
    pw = pwd.getpwnam(user)
    for dirpath, dirnames, filenames in os.walk(run):
        for name in [".", *dirnames, *filenames]:
            os.chown(Path(dirpath) / name, pw.pw_uid, pw.pw_gid, follow_symlinks=False)


def _file_of(test_id: str, framework: str, work: Path) -> str | None:
    if framework == "pytest":
        return test_id.split("::")[0]
    parts = test_id.split(".")
    for i in range(len(parts), 0, -1):
        candidate = Path(*parts[:i]).with_suffix(".py")
        if (work / candidate).is_file():
            return str(candidate)
    return None


MOVED_ON = "another session started in the project before it was copied"


def _copy(runner: _Runner, root: Path, work: Path, payload: dict) -> str | None:
    """Copy the project (COPY_PROJECT), and name in the check's payload what
    could not be copied. The error, or None."""
    code, said = runner.run(
        [runner.iso.python, "-I", "-c", COPY_PROJECT, str(root), str(work), json.dumps(sorted(SKIP_DIRS))], runner.run_dir, stderr=True
    )
    if code is None:
        return "ran out of time copying the project"
    if code != 0:
        return f"copying the project exited with {code}: {_last_line(said)}"
    left = json.loads(next(line for line in reversed(said.splitlines()) if line.startswith("[")))
    if left:
        payload["not_copied"] = [str(name).encode(errors="replace").decode() for name in left[:50]]
    return None


def isolation_event(
    root: Path, cfg: Config, session_id: str, state: State, added: Iterable[str] = (), event_id: str | None = None,
    still_its: Callable[[], bool] | None = None,
) -> Event:
    """Rule 2's isolation re-run (RKA jrn_01M7H11MZ72N1FEQ01P1D5JQ2Y), for a
    session that added tests and whose last test run passed: every test runs
    alone, in a copy of the project, so no test can pass on state another
    left behind. A test that fails alone, a collection error, running out of
    the budget or any error of the runner fails the check. The tests are
    code the agent wrote, so they run only through the confinement command,
    in a fresh directory handed to `user` (cfg.isolation), and the project
    is copied there by a confined command too; without both an
    interpreter and that command nothing runs, and the check fails with the
    added tests (`added`) as its paths. `still_its` is asked once the project
    is copied: False when another session may have changed it by then."""
    iso = cfg.isolation
    payload: dict = {"check": "modification", "on": "isolation", "passed": False, "tests": 0, "failed": [], "paths": []}
    if stopped := _not_started(cfg, root):
        payload |= {"paths": sorted(added), **stopped}
    else:
        try:
            with _run_directory(iso, ISOLATION_RUN) as run:
                work = run / "project"
                (run / "tmp").mkdir()
                if iso.user:
                    _hand_to(run, iso.user)
                runner = _Runner(iso, run, root, cfg.ledger_dir)
                error = _copy(runner, root, work, payload)
                ids = None
                if error is None and still_its is not None and not still_its():
                    error = MOVED_ON
                if error is None:
                    runner.over(work)
                    framework = _framework(iso.python, iso.framework, work, runner)
                    ids, error = _collect(iso.python, framework, work, runner)
                if ids is not None:
                    with ThreadPoolExecutor(max_workers=iso.workers) as pool:
                        results = list(pool.map(lambda it: _alone(iso.python, framework, it[0], it[1], work, runner), enumerate(ids)))
                    failed = [t for t, ok in zip(ids, results) if ok is False]
                    if any(ok is None for ok in results):
                        error = f"ran out of time ({iso.budget_seconds:g}s) running the tests alone"
                    files = {f for t in failed if (f := _file_of(t, framework, work))}
                    payload |= {"tests": len(ids), "failed": failed[:50], "paths": sorted(str(root / f) for f in files)}
        except Exception as err:  # noqa: BLE001 - any failure of the re-run fails the check
            error = f"re-run failed: {type(err).__name__}: {err}"
        payload["passed"] = error is None and not payload["failed"]
        if error:
            payload["error"] = error
    return Event.new(Kind.CHECK, Actor.RUNNER, session_id, payload, state_hash=state.hash(), id=event_id)


def outcome_events(
    root: Path, cfg: Config, session_id: str, state: State, event_id: str | None = None, pin: dict | None = None,
    still_its: Callable[[], bool] | None = None,
) -> list[Event]:
    """The user's outcome check of the session's work (DESIGN_V2 5.3): their
    command (cfg.outcome, `{python}` standing for the isolation interpreter)
    runs once the session has ended in a copy of the project, through the
    isolation re-run's confinement and in a fresh directory handed to its
    user, within the outcome budget. With a `pin` (docs/E5.md) the copy first
    gets the user's pinned tests and test configuration back, the command
    defaults to pytest over the pinned tests, and each pinned test the output
    reports failed is added to the output as the sentence that may attest a
    record. The user's command passes when it exits 0; the default one must
    also show that the pinned tests ran (RUN_PINNED), and one that exits 0
    without showing it gives no verdict: the check stays due. The verdict is
    a runner check; what the command printed is an observation of the
    environment the miner may cite. Without an interpreter and a confinement
    command nothing runs and the check fails; any error of the runner fails
    it too. When `still_its`, asked once the project is copied, says that
    another session may have changed it by then, there is no verdict either."""
    iso, out = cfg.isolation, cfg.outcome
    payload: dict = {"check": "outcome", "passed": False}
    observed: dict | None = None
    pinned = bool(pin and pin.get("tests"))
    if pin:
        payload["pin"] = True
    nothing = None if out.command or pinned else "checks.outcome.command is not set, and no Python test is pinned"
    unproven = False
    if stopped := _not_started(cfg, root, nothing):
        payload |= stopped
    else:
        try:
            with _run_directory(iso, OUTCOME_RUN) as run:
                work, report, key = run / "project", run / "report", secrets.token_hex(16)
                command = out.command or pinned_command(pin, report, root)
                (run / "tmp").mkdir()
                report.write_text(key)
                if pin:
                    # Out of the blob store before the directory changes hands; a
                    # missing blob raises, and the check fails closed.
                    (run / "pins").mkdir()
                    for sha in set(pin["files"].values()):
                        shutil.copyfile(cfg.ledger_dir / "blobs" / sha, run / "pins" / sha)
                if iso.user:
                    _hand_to(run, iso.user)
                runner = _Runner(replace(iso, budget_seconds=out.budget_seconds), run, root, cfg.ledger_dir)
                error = _copy(runner, root, work, payload)
                if error is None and still_its is not None and not still_its():
                    owed = {"check": "outcome", "status": "due", "error": MOVED_ON}
                    return [Event.new(Kind.CHECK, Actor.RUNNER, session_id, owed, state_hash=state.hash(), id=event_id)]
                # Before any of the project's code: an interpreter without pytest exits with 1, as failing tests do.
                if error is None and not out.command and (why := _not_starting(runner, cfg, run)):
                    error, payload["why"] = "could not start", why
                if error is None and pin:
                    config = [*cfg.check_config_globs, *sorted(PYTEST_FILES)]
                    code, said = runner.run(
                        [iso.python, "-I", "-c", RESTORE_PINS, str(work), str(run / "pins"), json.dumps(pin["files"]),
                         json.dumps(cfg.check_test_globs), json.dumps(config), json.dumps(sorted(SKIP_DIRS))],
                        run, stderr=True,
                    )
                    if code != 0:
                        error = "ran out of time putting the pinned tests back" if code is None else (
                            f"putting the pinned tests back exited with {code}: {_last_line(said)}")
                if error is None:
                    runner.over(work)
                    code, printed = runner.run([a.replace("{python}", iso.python) for a in command], work, stderr=True)
                    late = code is None
                    if not out.command:
                        code, doubt = _pinned_verdict(code, report, key, pin, root)
                        error, unproven = f"exited with 0, but {doubt}" if doubt else None, doubt is not None
                    said = pins.failed(printed, pin) if pin and code not in (0, None) else []
                    tail = "".join(f"\n{s}" for s in said)
                    observed = {"tool": OUTCOME_CHECK, "exit_code": code,
                                "output": printed[-max(cfg.payload_max_chars - len(tail), 0) :] + tail}
                    if said:
                        observed["failed"] = said
                    if late:
                        error = f"ran out of time ({out.budget_seconds:g}s)"
                    elif code:
                        payload["exit_code"] = code
        except Exception as err:  # noqa: BLE001 - any failure of the check fails it
            error = f"outcome check failed to run: {type(err).__name__}: {err}"
        payload["passed"] = error is None and observed is not None and observed["exit_code"] == 0
        if error:
            payload["error"] = error
        if unproven:
            # Neither a pass nor a failure of the user's tests. The code under test chose how the run ended, after
            # the session's coin was tossed, so the check stays owed, which counts against a trial in both arms.
            del payload["passed"]
            payload["status"] = "due"
    verdict = Event.new(Kind.CHECK, Actor.RUNNER, session_id, payload, state_hash=state.hash(), id=event_id)
    if observed is None:
        return [verdict]
    return [verdict, Event.new(Kind.TOOL_RESULT, Actor.ENV, session_id, observed, state_hash=state.hash())]
