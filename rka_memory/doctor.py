"""`rka-memory doctor`: is the memory working, in counts and times only.

The agent may run this (rka_memory/ledger/guard.py), so it prints nothing a
record says and nothing a session contained: no record text, no prompts, no
tool output, no error messages (a hook error's message can quote its input).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib import metadata

from rka_memory.config import Config, user_config_path
from rka_memory.domain import Actor, Kind
from rka_memory.ledger import health
from rka_memory.service import Memory


def _miner(cfg: Config) -> str:
    name = health.miner_name(cfg)
    if name == health.NO_CLI:
        name += " (neither the claude nor the codex CLI is on PATH)"
    when, failure = health.miner_last(cfg)
    if when is None or cfg.miner_backend == "none":
        return name
    return f"{name}; last run {when} " + (f"failed: {failure}" if failure else "worked")


def _config(cfg: Config) -> list[str]:
    path = user_config_path()
    if not cfg.mistakes:
        return [f"config: {path if path.exists() else 'the defaults; no file at ' + str(path)}"]
    return [f"config: MISTAKE in {path}: {said}" for said in cfg.mistakes] + [
        "until the config is fixed: sessions are recorded, no notes are given, nothing is mined"
    ]


def report(memory: Memory, now: datetime | None = None) -> list[str]:
    cfg = memory.cfg
    now = now or datetime.now(UTC)
    try:
        version = metadata.version("rka-memory")
    except metadata.PackageNotFoundError:
        version = "unknown"
    world = memory.world()
    starts = [s.started.ts for s in world.sessions.values() if s.started is not None]
    week = (now - timedelta(days=7)).isoformat()
    ended = [s for s in world.sessions.values() if s.ended is not None]
    mined = {s.id for s in ended if s.mined_through is not None}
    count, when, event, kind = health.hook_errors(cfg.ledger_dir / health.HOOK_ERRORS)
    rungs: dict[str, int] = {}
    for rec in world.records.values():
        key = rec.rung.value if rec.rung else "-"
        rungs[key] = rungs.get(key, 0) + 1
    prompts = [e.actor for e in world.events.values() if e.kind is Kind.USER_MSG]
    typed, composed = prompts.count(Actor.USER), prompts.count(Actor.APP)
    lines = [
        f"rka-memory {version}",
        *_config(cfg),
        f"ledger: {cfg.ledger_dir} ({'present' if (cfg.ledger_dir / 'ledger.jsonl').is_file() else 'no ledger yet'})",
        f"events: {len(world.events)}; sessions: {len(world.sessions)}, {sum(t >= week for t in starts)} started in the last 7 days",
        f"unreadable ledger lines: {memory.ledger.skipped + world.malformed}",
        f"last session start: {max(starts) if starts else 'never'}",
        f"ended sessions mined: {len(mined)} of {len(ended)}",
        f"records by rung: {', '.join(f'{k} {v}' for k, v in sorted(rungs.items())) or 'none'}",
        f"miner: {_miner(cfg)}",
        f"hook errors: {count}" + (f"; latest {when} in {event} ({kind or 'unknown type'})" if count else ""),
        f"guard: {'on' if cfg.hooks_guard else 'off'}",
        f"prompts: author {cfg.prompts_author}; logged {typed} typed by the user, {composed} composed by an application",
        f"skills: {cfg.skills_dir if cfg.skills_export_files else 'not exported'}"
        + (f" and {cfg.skills_codex_dir}" if cfg.skills_export_files and cfg.skills_codex_dir else ""),
        f"RKA Core sync: {'project ' + cfg.core_project_id if cfg.core_project_id else 'not configured'}",
    ]
    return lines
