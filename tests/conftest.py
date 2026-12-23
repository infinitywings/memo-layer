import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))

import ledger_builder


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    """The experiments' harness needs the Agent SDK, which the package does not: its tests are skipped where it is missing."""
    try:
        return (yield)
    except ModuleNotFoundError as exc:
        if exc.name != "claude_agent_sdk":
            raise
        pytest.skip("needs the Agent SDK: uv sync --group e4")


@pytest.fixture(autouse=True)
def typed_prompts(monkeypatch):
    """Hook tests stand in for a person at the terminal CLI; a test of an
    application's prompts sets the entry point or `prompts.author` itself."""
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")


@pytest.fixture(autouse=True)
def validation(request, monkeypatch) -> dict:
    """The part of the config that says how records are validated: nothing, so
    a test runs under the rules users get, unless it is marked `threshold`,
    or `trials` for randomized trials switched on. `cfg()`, `memory` and
    `user_config` all read it, so one test never mixes the two by accident."""
    chosen = {"gate": {"validation": "threshold"}} if request.node.get_closest_marker("threshold") else {}
    on = {"trials": {"enabled": True}} if request.node.get_closest_marker("trials") else {}
    monkeypatch.setattr(ledger_builder, "VALIDATION", chosen)
    monkeypatch.setattr(ledger_builder, "TRIALS", on)
    return chosen | on


@pytest.fixture
def memory(tmp_path, monkeypatch, validation):
    """A Memory over an empty ledger in a temp dir, with skills exported to tmp."""
    from rka_memory import config as config_mod
    from rka_memory.service import Memory

    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(tmp_path / "none.yaml"))
    # In a file, so that every Memory.open() a hook makes reads it too.
    (tmp_path / "none.yaml").write_text(yaml.safe_dump(validation))
    cfg = config_mod.load(overrides={"skills": {"dir": str(tmp_path / "skills")}, "miner": {"backend": "none"}})
    return Memory.open(cfg)
