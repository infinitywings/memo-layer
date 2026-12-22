"""scripts/confine_check.py, which continuous integration runs on Linux and
macOS, notices a confinement that does not confine. A check that always
passes would say the macOS sandbox works, where nothing else runs it."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_fix_check import needs_bwrap

ROOT = Path(__file__).resolve().parent.parent
# The temporary directory of a test is in /tmp, which the confinement empties whatever it does with the home directory.
SETUP = """
import sys
sys.path.insert(0, sys.argv[1])
import confine_check
from rka_memory import confine
confine.OTHERS = ()
command = confine.command
"""
BROKEN = {
    "nothing is confined": ("confine.command = lambda *a, **k: ['/usr/bin/env']", ("the_home_directory", "no_network")),
    "the network is open": ("confine.command = lambda *a, **k: [w for w in command(*a, **k) if w != '--unshare-net']", ("no_network",)),
    "the home directory is shown": ("confine.homes = lambda: []", ("the_home_directory",)),
}


def run(home: Path, broken: str = "") -> subprocess.CompletedProcess:
    code = f"{SETUP}{broken}\nsys.exit(confine_check.main())"
    env = {k: v for k, v in os.environ.items() if not k.startswith("RKA_")} | {"HOME": str(home)}
    return subprocess.run([sys.executable, "-c", code, str(ROOT / "scripts")], capture_output=True, text=True, env=env, timeout=120)


@needs_bwrap
def test_the_check_passes_and_what_it_hides_was_in_the_users_own_home_directory(tmp_path):
    """Made in /tmp, it would be hidden on Linux for another reason."""
    done = run(tmp_path, "made = confine_check.tempfile.TemporaryDirectory\n"
                         "confine_check.tempfile.TemporaryDirectory = lambda **k: print('made in', k.get('dir')) or made(**k)")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"made in {tmp_path}\n" in done.stdout
    assert list(tmp_path.iterdir()) == []


@needs_bwrap
@pytest.mark.parametrize("name", BROKEN)
def test_the_check_fails_when(tmp_path, name):
    broken, said = BROKEN[name]
    done = run(tmp_path, broken)
    assert done.returncode == 1, done.stdout + done.stderr
    assert all(words in done.stdout for words in said), done.stdout
