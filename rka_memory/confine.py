"""The confinement rka-memory brings along for the checks that run code the
agent wrote (`checks.isolation.confine: auto`): bubblewrap on Linux,
sandbox-exec on macOS. It is `scripts/e4_confine.sh`, which ran the
experiments, made fit for a user's own machine: a project and its
interpreter usually lie in the home directory, so these two are shown and the
rest of it is not.

A confined command has no network, writes only in the check's own directory,
and reads neither the home directory nor the ledger. On Linux it also gets
an empty /tmp and /run, where other programs keep their sockets, and sees
the copy of the project under the project's own path, so a package installed
in editable mode is imported from the copy. On macOS the profile starts from
allow-default, because a deny-default one that still runs Python breaks
between releases: other programs' services and files outside the home
directory stay reachable there.

Pure but for looking at the file system: it returns the words to put before a
command, and runs nothing.
"""

from __future__ import annotations

import os
import pwd
import shutil
import sys
from pathlib import Path
from typing import Iterable

AUTO = ("auto",)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Where a system keeps bwrap. Not the caller's PATH: a project may put its own directories on it.
SYSTEM_PATH = "/usr/bin:/bin:/usr/local/bin:/run/current-system/sw/bin:/home/linuxbrew/.linuxbrew/bin"
# Directories whose files and sockets belong to other programs.
OTHERS = ("/tmp", "/var/tmp", "/run")


def missing(platform: str = sys.platform) -> str | None:
    """What `auto` needs and this machine lacks, or None."""
    if platform.startswith("linux"):
        return None if shutil.which("bwrap", path=SYSTEM_PATH) else "bubblewrap (the `bwrap` command) is not installed"
    if platform == "darwin":
        return None if os.access(SANDBOX_EXEC, os.X_OK) else f"{SANDBOX_EXEC} is missing"
    return f"rka-memory has no confinement for {platform}"


def homes() -> list[str]:
    """The user's home directory, by the account and by $HOME, which a caller may have moved."""
    found = {os.path.realpath(h) for h in (pwd.getpwuid(os.getuid()).pw_dir, os.environ.get("HOME", "")) if h}
    return sorted(h for h in found if h != "/" and os.path.isdir(h))


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == r or path.startswith(r + "/") for r in roots)


def _real_home(path: str) -> str:
    """`path` with a home directory named through a link (/home to /var/home) named as it is."""
    for home in (pwd.getpwuid(os.getuid()).pw_dir, os.environ.get("HOME", "")):
        if home and _under(path, [home]):
            return os.path.realpath(home) + path[len(home):]
    return path


def _made_from(binary: str) -> str | None:
    """The directory of the interpreter a virtual environment says it was
    made from: the first `home` in its pyvenv.cfg, the one Python reads. An
    environment in the project is the agent's to write, so the line alone
    shows nothing: an interpreter has to be there."""
    try:
        lines = Path(os.path.dirname(os.path.dirname(binary)), "pyvenv.cfg").read_text().splitlines()
    except (OSError, ValueError):
        return None
    found = next((value.strip() for key, _, value in (line.partition("=") for line in lines) if key.strip().lower() == "home"), "")
    if not os.path.isabs(found):
        return None
    return found if any(os.path.isfile(p) and os.access(p, os.X_OK) for p in Path(found).glob("python*")) else None


def interpreter(python: str) -> list[str]:
    """The directories an interpreter needs to start: its environment, that
    of every link on the way to the real binary (a virtual environment's
    python is a link, and uv names an interpreter's directory by a link too),
    and the one a virtual environment was made from (`_made_from`). Where one
    of them is or holds the home directory, only the directory with the
    binary in it: `~/bin/python` must not show the whole home."""
    todo, binaries = [os.path.abspath(shutil.which(python) or python), os.path.realpath(python)], []
    while todo and len(binaries) < 40:
        binary = _real_home(todo.pop(0))
        if binary in binaries:
            continue
        binaries.append(binary)
        if os.path.islink(binary):
            todo.append(os.path.normpath(os.path.join(os.path.dirname(binary), os.readlink(binary))))
        if folder := _made_from(binary):
            todo += [os.path.join(folder, "python"), os.path.join(os.path.realpath(folder), "python")]
    dirs: list[str] = []
    for binary in binaries:
        folder = os.path.dirname(binary)
        prefix = os.path.dirname(folder) if os.path.basename(folder) == "bin" else folder
        shown = next((d for d in (prefix, folder) if not any(_under(h, [d]) for h in homes())), None)
        if shown and shown not in dirs and os.path.isdir(shown):
            dirs.append(shown)
    return dirs


def command(run: str, readable: Iterable[str], hidden: Iterable[str], stand_in: tuple[str, str] | None = None,
            platform: str = sys.platform) -> list[str]:
    """The words before a confined command: `run` writable, `readable` shown
    although they lie in a directory that is not, `hidden` never shown.
    `stand_in` (copy, project) shows the copy under the project's path, where
    the system can; elsewhere the project itself is readable."""
    if platform == "darwin":
        shown = [*readable, *([stand_in[1]] if stand_in else [])]
        return [SANDBOX_EXEC, "-p", _profile(run, shown, hidden)]
    return [shutil.which("bwrap", path=SYSTEM_PATH) or "bwrap", *_mounts(run, readable, hidden, stand_in), "--"]


def _mounts(run: str, readable: Iterable[str], hidden: Iterable[str], stand_in: tuple[str, str] | None) -> list[str]:
    """bubblewrap's arguments. A later mount covers an earlier one, so the
    order is the root, what is emptied, what is shown of it, what is hidden
    again, and the one writable directory."""
    emptied = [d for d in (*homes(), *OTHERS) if os.path.isdir(d) and not os.path.islink(d)]
    out = ["--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--proc", "/proc", "--unshare-net", "--unshare-ipc",
           "--die-with-parent", "--new-session"]
    for d in emptied:
        out += ["--tmpfs", d]
    out += ["--ro-bind-try", "/run/current-system", "/run/current-system"]  # NixOS keeps its programs behind it
    if stand_in:
        out += ["--bind", *stand_in]
    for d in readable:
        if _under(d, [*emptied, *([stand_in[1]] if stand_in else [])]) and os.path.isdir(d):
            out += ["--ro-bind", d, d]
    for d in hidden:
        if os.path.isdir(d):
            out += ["--tmpfs", os.path.realpath(d)]
    return [*out, "--bind", run, run]


def _profile(run: str, readable: Iterable[str], hidden: Iterable[str]) -> str:
    """sandbox-exec's profile. The last rule that matches decides, and paths are compared resolved."""

    def paths(found: Iterable[str]) -> str:
        quoted = (os.path.realpath(p).replace("\\", "\\\\").replace('"', '\\"') for p in found)
        return " ".join(f'(subpath "{p}")' for p in quoted)

    rules = [
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        f'(allow file-write* (literal "/dev/null") (literal "/dev/dtracehelper") {paths([run])})',
    ]
    if homes():
        rules.append(f"(deny file-read* {paths(homes())})")
    rules.append(f"(allow file-read* {paths([*readable, run])})")
    if homes():
        rules.append(f"(allow file-read-metadata {paths(homes())})")
    kept_back = [d for d in hidden if os.path.isdir(d)]
    if kept_back:
        rules.append(f"(deny file-read* {paths(kept_back)})")
    return "".join(rules)
