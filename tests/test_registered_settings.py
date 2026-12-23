"""Trials are off by default since 2026-12-22 (docs/DESIGN_V4.md D8). What was registered with trials on still runs, and is
still read, with trials on."""

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from rka_memory import config as config_mod
from rka_memory.workload import runner
from rka_memory.workload import stream as stream_mod

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import e2_analysis  # noqa: E402
import e3_bench  # noqa: E402
import e4_sdk_bench as e4  # noqa: E402
import e6_bench as e6  # noqa: E402
import e14_bench as e14  # noqa: E402
import v2_replay  # noqa: E402


@pytest.mark.parametrize("name", ["e2/calc.yaml", "e2b/calc-route.yaml", "scenarios/37-open-entry.yaml"])
def test_the_workload_runner_switches_trials_on_unless_the_stream_says_otherwise(tmp_path, name):
    stream = stream_mod.load(REPO / "workload" / name)
    for said, on in (({}, True), ({"trials": {"enabled": False}}, False)):
        paths = runner.RunPaths.under(tmp_path / str(on), tmp_path / "w")
        paths.root.mkdir()
        run = SimpleNamespace(paths=paths, stream=replace(stream, config=config_mod.merge(stream.config, said)), arms=("gated",), protected=lambda: [], confine=None, dsh="none")
        runner.StreamRun._setup(run, 1, None)
        cfg = config_mod.load(paths.config)
        assert cfg.trials.enabled is on and cfg.packet_status is False


def test_the_benches_name_the_setting_they_were_registered_with(tmp_path, monkeypatch):
    monkeypatch.delenv("RKA_MEMORY_DIR", raising=False)
    assert e3_bench.memory_config(tmp_path, model="m", base_url="http://127.0.0.1:1", notepad_on=False).trials.enabled
    for cls, report in ((e4.Run, False), (e14.Run, True)):
        made = cls("calc", "gated-start", 1, tmp_path / "w", tmp_path / "o", "m").memory_config()
        assert made["trials"] == {"enabled": True} and made["packet"] == {"status": report, "arms": ["gated"]}
    run = SimpleNamespace(ledger=tmp_path, arm="gated", model="m", out=tmp_path, python=Path(sys.executable), deny=(), scratch=tmp_path)
    monkeypatch.setattr(e6, "check_command", lambda task: ["true"])
    assert e6.Run.config(run, {})["trials"] == {"enabled": True}


def test_a_saved_run_that_does_not_name_the_setting_is_read_with_trials_on(tmp_path):
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "ledger.jsonl").write_text("")
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"packet": {"arms": ["gated"]}}))
    assert v2_replay.load(tmp_path / "ledger" / "ledger.jsonl")[1].trials.enabled
    for script in ("arms_summary", "e2_analysis", "e2c_analysis", "e6_analysis", "miner_replay", "v2_replay"):
        text = (REPO / "scripts" / f"{script}.py").read_text()
        assert "load_saved(" in text and "config_mod.load(path=" not in text, script
    assert e2_analysis.config_mod is config_mod
