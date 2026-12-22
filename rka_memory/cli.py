"""`rka-memory` command line. Handlers import lazily so each stays cheap."""

from __future__ import annotations

import argparse
import gc
import json
import re
import sys
from rka_memory.config import ARMS
from rka_memory.domain import DELIVERABLE, clock_now, printable
from pathlib import Path


def _memory(tolerant: bool = False):
    from rka_memory import config as config_mod
    from rka_memory.service import Memory

    cfg = config_mod.load_tolerant()
    if cfg.mistakes and not tolerant:
        raise SystemExit(f"rka-memory: {config_mod.user_config_path()}: {'; '.join(cfg.mistakes)}")
    memory = Memory.open(cfg)
    memory.from_user_config = True
    return memory


def _print(obj) -> None:
    """JSON for a terminal: what a note says was chosen by a model, so no character of it that a terminal acts on goes out as it is."""
    text = json.dumps(obj, indent=2, ensure_ascii=False, default=str)
    print("".join(ch if ch.isprintable() or ch == "\n" else json.dumps(ch)[1:-1] for ch in text))


def _fail(why: object) -> int:
    print(f"rka-memory: {why}", file=sys.stderr)
    return 1


class _Version(argparse.Action):
    """`--version`, looked up only when asked for: hooks start this parser at every tool call."""

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        from importlib import metadata

        try:
            version = metadata.version("rka-memory")
        except metadata.PackageNotFoundError:
            version = "unknown"
        print(f"rka-memory {version}")
        parser.exit()


def cmd_hook(args) -> int:
    from rka_memory.ledger import hooks

    # JSON is UTF-8 whatever the locale says, and one bad byte must not cost the call.
    status = hooks.main(args.event, sys.stdin.buffer.read().decode("utf-8", errors="replace"), agent=args.agent)
    # The process ends here. Without this Python first takes apart, object by
    # object, the log the hook read.
    gc.freeze()
    return status


def cmd_finish(args) -> int:
    from rka_memory.ledger import hooks

    # As in the hooks: a mistake in the config, saved since the session ended, must not cost it its check.
    mem = _memory(tolerant=True)
    try:
        hooks.finish_session(mem, args.name)
    except Exception:
        # Nobody reads what a detached process prints: the next session start tells the user, as of a hook.
        hooks.log_error(mem.cfg.ledger_dir, "SessionEnd", args.name)
        raise
    return 0


def cmd_gate(args) -> int:
    from rka_memory.skills.export import bring_up_to_date

    mem = _memory()
    moves = mem.gate()
    if moves:
        bring_up_to_date(mem)
    _print([{"record_id": m.payload["record_id"], "kind": m.kind.value, **m.payload} for m in moves])
    return 0


def cmd_mine(args) -> int:
    from rka_memory.ledger import health
    from rka_memory.miner import backends, miner

    mem = _memory()
    try:
        backend = backends.backend_for(mem.cfg)
    except ValueError as exc:
        return _fail(exc)
    result = health.mine(mem, args.session_id, force=args.force)
    _print(result.to_json())
    if result.status in (miner.MineStatus.MINED, miner.MineStatus.NOTHING_NEW):
        return 0
    why = result.detail
    if backend is backends.none and result.status is miner.MineStatus.NO_OUTPUT:
        why = "no model to mine with: miner.backend is none, or auto found neither the claude nor the codex CLI on PATH"
    return _fail(f"mining {args.session_id} failed ({result.status.value}): {why}")


def cmd_export_skills(args) -> int:
    from rka_memory.skills import export

    _print(export.export_skills(_memory()).to_json())
    return 0


def cmd_metrics(args) -> int:
    from rka_memory.audit import metrics

    mem = _memory()
    report = metrics.compute(mem.world(), mem.cfg, clock_now())
    if args.write:
        path = metrics.write_daily(report, mem.cfg)
        print(f"wrote {path}", file=sys.stderr)
    _print(report)
    return 0


def cmd_status(args) -> int:
    from rka_memory.kernel.views import unsettled

    mem = _memory()
    world = mem.current()
    labels = mem.labels(world)
    waiting = set(unsettled(world, labels, mem.cfg))
    # As labelled now: a changed setting moves records before the next session writes the move down.
    rung_of = {rid: labels.by_id[rid].rung for rid in world.records}
    rows = sorted(world.records.values(), key=lambda r: (-rung_of[r.id].order, r.id))
    for r in rows:
        rung = rung_of[r.id].value
        others = [o for o in world.wordings(r.id) if rung_of[o] in DELIVERABLE] if rung_of[r.id] not in DELIVERABLE else []
        note = f"  (in force in other words: {', '.join(others)})" if others else ""
        note = f"  (you said this and it is not in force: `rkm confirm {r.id}` if it is your rule)" if r.id in waiting else note
        print(f"{rung:4} {r.id}  {r.spec.kind.value:10}  {printable(r.spec.content[:90])}{'…' if len(r.spec.content) > 90 else ''}{note}")
    print(f"\n{len(world.events)} events, {len(world.sessions)} sessions, {len(world.records)} records", file=sys.stderr)
    if waiting:
        print("`rka-memory explain <id>` says why a rule of yours is not in force", file=sys.stderr)
    if world.anomalies:
        print(f"{len(world.anomalies)} skipped rung changes (gate races): run `rka-memory replay`", file=sys.stderr)
    return 0


def cmd_explain(args) -> int:
    mem = _memory()
    if args.record_id not in mem.world().records:
        return _fail(f"unknown record {args.record_id}")
    _print(mem.explain(args.record_id))
    return 0


def cmd_graph(args) -> int:
    from rka_memory import graph

    mem = _memory()
    world = mem.world()
    if args.trace:
        found = graph.traces(world, mem.cfg)
        gaps = [t.to_json() for t in found if not t.evidence]
        _print({"delivered": len(found), "traced": len(found) - len(gaps), "gaps": gaps})
        return 1 if gaps else 0
    g = graph.project(world, mem.cfg)
    if args.record is not None:
        if args.record not in world.records:
            print(f"unknown record {args.record}", file=sys.stderr)
            return 2
        g = g.around(args.record, args.depth)
    _print(g.to_json())
    return 0


NO_TERMINAL = (
    "rka-memory: verdicts are typed by the user in a terminal; this command has none on stdin, as when an agent's "
    "tool runs it. Type it yourself in a terminal, or as `rkm ...` for your whole prompt in Claude Code or Codex."
)


def _has_a_terminal() -> bool:
    """A verdict counts as the user's. Agents run their shell tools without a
    terminal, so a verdict from a process that has none is refused. This
    raises the bar and is no proof that a person typed it: a process can
    open a pseudo-terminal (`script`, `expect`). The guard denies the agent
    any command that names the CLI, and the hardened install's sandbox keeps
    the agent's commands from writing the ledger at all."""
    if sys.stdin.isatty():
        return True
    print(NO_TERMINAL, file=sys.stderr)
    return False


def cmd_verdict(args) -> int:
    if not _has_a_terminal():
        return 2
    from rka_memory.commands import vouched
    from rka_memory.skills.export import bring_up_to_date

    mem = _memory()
    if args.record_id not in mem.world().records:
        return _fail(f"unknown record {args.record_id}; nothing recorded")
    ev = mem.verdict(args.record_id, confirm=args.command == "confirm", reason=getattr(args, "reason", ""))
    moves = mem.gate()
    files = bring_up_to_date(mem, {args.record_id, *(m.payload.get("record_id") for m in moves)})
    out = {"event_id": ev.id, "moves": [m.payload for m in moves if m.payload.get("record_id") == args.record_id]}
    if args.command == "confirm":
        out["now"] = vouched(mem, args.record_id).removeprefix(". ")
    world = mem.world()
    others = [r for r in world.wordings(args.record_id) if world.records[r].rung in DELIVERABLE]
    _print({**out, "in_force_in_other_words": others} if others and args.command == "reject" else out)
    for said in files:
        print(f"rka-memory: {said}", file=sys.stderr)
    return 0


def cmd_rkm(args) -> int:
    """A typed rkm command from the user's own shell (rka_memory/commands.py).
    The words are text, options and all, except that asking for help must not
    confirm a record, nor may an option of a command that takes no text."""
    from rka_memory.commands import NO_TEXT, CommandError, run
    from rka_memory.service import CLI_SESSION

    words = list(args.words)
    verb = next((w for w in words if w != "--"), "").lower()
    text_at = 3 if verb in ("update", "close") else 2  # after the verb, the id and a condition
    dashes = words[: text_at + 1].index("--") if "--" in words[: text_at + 1] else None
    # Before a `--` that ends the options; one further on belongs to the text (`npm test -- --watch`).
    typed = words[:dashes]
    if dashes is not None:
        del words[dashes]
    if {"-h", "--help"} & set(typed[: text_at + 1]):
        args.show_help()
        return 0
    if verb in NO_TEXT and any(re.match(r"--?\w", w) for w in typed):
        print(f"rka-memory: `rkm {verb}` takes no options; nothing recorded", file=sys.stderr)
        return 2
    if not _has_a_terminal():
        return 2

    try:
        print(run(_memory(), "rkm " + " ".join(words), CLI_SESSION))
    except CommandError as err:
        print(str(err), file=sys.stderr)
        return 1
    return 0


def cmd_tests(args) -> int:
    """Pin the project's tests as the user's, or show the pin (docs/E5.md)."""
    import hashlib

    from rka_memory.ledger import checks
    from rka_memory.ledger import state as state_mod

    mem = _memory()
    project = state_mod.detect(Path(args.cwd).resolve(), mem.cfg).project
    if not project:
        print("rka-memory: no project here", file=sys.stderr)
        return 1
    if args.action == "pin":
        if not _has_a_terminal():
            return 2
        try:
            payload = mem.pin_tests(project, tuple(args.paths), include_agent_written=args.include_agent_written).payload
        except checks.NothingToPin as err:
            print(f"rka-memory: nothing pinned; no test in {project} under: {', '.join(err.where)}", file=sys.stderr)
            print("  give test files or directories by their path from the project's root; an earlier pin stands", file=sys.stderr)
            _left_out(err.payload, sys.stderr)
            return 1
        print(f"pinned {len(payload['files'])} files in {project}, {sum(len(t) for t in payload['tests'].values())} tests")
        _left_out(payload, sys.stdout)
        if unnamed := [rel for rel, named in payload["tests"].items() if not named]:
            print(f"  no test found by name: {', '.join(unnamed)}")
            print("    inherited tests and tests made at run time still count, but the next session is not told the name of one that fails;")
            print("    when pytest finds no test in any pinned file, the check fails")
        _say_if_it_cannot_run(mem.cfg, Path(project), payload, checks.try_out(mem.cfg, Path(project)))
        return 0
    pin = mem.world().pins.get(project)
    if pin is None:
        print(f"no tests pinned in {project}; `rka-memory tests pin` makes them your check")
        return 0
    print(f"pinned {pin.ts}: {len(pin.payload['files'])} files, {sum(len(t) for t in pin.payload['tests'].values())} tests")
    for rel, sha in sorted(pin.payload["files"].items()):
        path = Path(project) / rel
        now = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if now != sha:
            print(f"  {'missing' if now is None else 'differs from the pin'}: {rel}")
    print(_last_check(mem.world(), project))
    _say_if_it_cannot_run(mem.cfg, Path(project), pin.payload, checks.try_out(mem.cfg, Path(project)))
    return 0


def _left_out(payload: dict, to) -> None:
    for rel in payload["left_out"]:
        print(f"  left out, an agent session wrote it and you have not changed it: {rel}", file=to)
    for rel in payload["too_large"]:
        print(f"  left out, too large to keep: {rel}", file=to)
    for rel in payload["links"]:
        print(f"  left out, a link or a file outside the project: {rel}", file=to)


def _last_check(world, project: str) -> str:
    """How the check of the project's last session ended, in one line. One
    that gave no result is reported to no session, so the user learns the
    reason here. It can name files the agent made, so nothing in it may move
    the cursor."""
    from rka_memory.domain import printable
    from rka_memory.kernel.views import last_check

    last = last_check(world, project)
    if last is None:
        return "last check: none yet"
    found = last.payload
    how = "passed" if found.get("passed") else "failed" if "passed" in found else "no result"
    why = [str(found[key]) for key in ("error", "why") if found.get(key)]
    if "exit_code" in found:
        why.append(f"exit code {found['exit_code']}")
    if how == "no result" and not why:
        why.append("it still runs, or was cut off")
    return printable(f"last check: {last.ts}: {', '.join([how, *why])}")


def _say_if_it_cannot_run(cfg, project: Path, pin, why: str | None) -> None:
    """A pin whose check cannot run looks like one that works, so say it, and
    what turns it on. It stays off until the user writes it down: the tests
    run code the agent wrote."""
    from rka_memory.config import user_config_path

    if not cfg.outcome.command and not pin["tests"]:
        print("\nNo Python test is pinned: set checks.outcome.command to the command that runs your tests, or no session is checked.")
    if why is None:
        return
    found = next((str(p) for name in (".venv", "venv") if (p := project / name / "bin" / "python").exists()), "/path/to/python")
    print(f"\nThe check cannot run: {why}.")
    print("Until it can, no session is checked. Your tests run code the agent wrote, so turning it on is your decision:")
    print(f"put these two keys in {user_config_path()}, or change them there.\n")
    print("checks:\n  isolation:")
    print(f"    python: {found}   # an interpreter with pytest and your project's dependencies")
    print("    confine: auto   # no network, no writes outside a copy of the project, your home directory hidden; or a command of your own")


def cmd_review(args) -> int:
    """File claims awaiting the user's verdict (rka_memory/review.py)."""
    from rka_memory import review

    mem = _memory()
    if mem.cfg.review_per_session == 0:
        print("review is off; set review.per_session in the rka-memory config to list file claims", file=sys.stderr)
        return 0
    lines = review.take(mem.world(), mem.cfg)
    if args.json:
        _print([line.to_json() for line in lines])
    else:
        print(review.render(lines))
    return 0


def cmd_impact(args) -> int:
    mem = _memory()
    if args.record_id not in mem.world().records:
        print(f"unknown record {args.record_id}", file=sys.stderr)
        return 1
    _print(mem.impact(args.record_id))
    return 0


def cmd_packet(args) -> int:
    from rka_memory.ledger import state as state_mod

    mem = _memory()
    st = state_mod.detect(Path(args.cwd).resolve(), mem.cfg, model_id=args.model)
    from rka_memory.kernel import views

    world = mem.world()
    arm = args.arm or views.arm_for(clock_now().astimezone().date(), mem.cfg)
    pkt = views.packet(world, mem.labels(world), mem.cfg, st, arm=arm, channel="session_start")
    print(pkt.render() or f"(empty packet; arm={arm}, state={st.to_json()})")
    return 0


def cmd_replay(args) -> int:
    from rka_memory.world import project

    mem = _memory()
    world = project(mem.ledger.read())
    if args.session:
        sess = world.sessions.get(args.session)
        if sess is None:
            return _fail(f"unknown session {args.session}")
        for ev in sess.events:
            print(json.dumps(ev.to_json(), ensure_ascii=False))
        return 0
    _print(
        {
            "events": len(world.events),
            "sessions": len(world.sessions),
            "records": {r.id: r.rung.value if r.rung else None for r in world.records.values()},
            "anomalies": world.anomalies,
        }
    )
    return 0


def cmd_sync(args) -> int:
    from rka_memory.ledger import core

    return _core(lambda: core.sync(_memory()).to_json())


def cmd_pull(args) -> int:
    from rka_memory.ledger import core

    return _core(lambda: core.pull(_memory()).to_json())


def cmd_init(args) -> int:
    from rka_memory.ledger import core

    return _core(lambda: core.init_project(_memory(), name=args.name, project_id=args.project_id))


def _core(step) -> int:
    """Run a step against RKA Core. Without a project or a Core it says so in a line."""
    from rka_memory.ledger import core

    try:
        _print(step())
    except core.CoreError as exc:
        return _fail(exc)
    return 0


def cmd_install_hooks(args) -> int:
    from rka_memory.ledger import install

    target = Path(args.settings).expanduser()
    ledger, files, dirs = None, (), ()
    if args.harden:
        from rka_memory import config as config_mod

        ledger = config_mod.load().ledger_dir
        config_file = config_mod.user_config_path()
        if ledger.resolve() not in config_file.resolve().parents:
            print(f"--harden needs the config inside the ledger directory ({ledger}); it is at {config_file}", file=sys.stderr)
            return 2
        env, contained = install.installed_code()
        if not contained and not args.allow_editable:
            print(
                "--harden needs a non-editable install: this rka-memory runs source from a checkout an agent may edit. "
                "Install it with `uv tool install <path-to-rka-memory>` and run that copy.",
                file=sys.stderr,
            )
            return 2
        import shutil

        launcher = Path(args.command_path).expanduser()
        if not launcher.is_absolute():
            # `which` returns a relative path when PATH has a relative entry, and
            # a relative hook command would resolve inside the project.
            found = shutil.which(args.command_path)
            launcher = Path(found).resolve() if found else launcher
        if not launcher.is_absolute() or not launcher.is_file():
            print(f"--harden needs --command-path to name an existing absolute file; got {args.command_path!r}", file=sys.stderr)
            return 2
        args.command_path = str(launcher)
        files = (launcher,)
        dirs = install.interpreter_dirs()
    result = install.install_hooks(
        target, command=args.command_path, uninstall=args.uninstall, harden_ledger=ledger, extra_files=files, extra_dirs=dirs
    )
    _print(result)
    if not args.harden and not args.uninstall:
        print(
            "warning: without --harden the agent's Bash and Write tools can append to the ledger and forge events",
            file=sys.stderr,
        )
    return 0


def cmd_skills(args) -> int:
    """L3 skills valid for a session, for harness plugins that load skills
    themselves. With --session the offer is logged as a delivery."""
    from rka_memory.domain import Actor, Event, Kind, clock_now
    from rka_memory.ledger import state as state_mod
    from rka_memory.kernel.views import arm_for, session_arm, session_skills

    mem = _memory()
    world = mem.world()
    sess = world.sessions.get(args.session) if args.session else None
    if sess is not None and sess.started is not None:
        st = sess.state
    else:
        st = state_mod.detect(Path(args.cwd).resolve(), mem.cfg)
    known = sess is not None and sess.started is not None
    today = clock_now().astimezone().date()
    arm = session_arm(world, args.session, mem.cfg, today) if known else arm_for(today, mem.cfg)
    skills = session_skills(world, mem.labels(world), mem.cfg, st, arm)
    if known and skills:
        mem.append(
            Event.new(
                Kind.PACKET_DELIVERED,
                Actor.RUNNER,
                args.session,
                {"record_ids": [s["record_id"] for s in skills], "arm": arm, "channel": "skills"},
                state_hash=st.hash(),
            )
        )
    _print(skills)
    return 0


def cmd_jobs(args) -> int:
    from rka_memory import jobs

    jobs.loop(_memory(), args.every, rounds=1 if args.once else None, emit=lambda r: _print(r.to_json()))
    return 0


def cmd_workload_run(args) -> int:
    from rka_memory.workload import runner
    from rka_memory.workload.stream import StreamError

    try:
        return runner.run_all(
            Path(args.path), Path(args.out), args.dsh, Path(args.copy_to) if args.copy_to else None, tuple(args.only)
        )
    except (StreamError, FileNotFoundError, ValueError) as exc:
        print(f"rka-memory workload: {exc}", file=sys.stderr)
        return 2


def cmd_doctor(args) -> int:
    from rka_memory import doctor

    print("\n".join(doctor.report(_memory(tolerant=True))))
    return 0


def cmd_mcp(args) -> int:
    from rka_memory.mcp import server

    server.main(project_from_agent=args.project_from_agent)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rka-memory", description="Validity-gated memory for Claude Code agents")
    p.add_argument("--version", action=_Version, nargs=0, help="print the installed version and exit")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("hook", help="Claude Code or Codex hook entrypoint (reads hook JSON on stdin)")
    s.add_argument("event")
    s.add_argument("--agent", choices=["claude_code", "codex"], default="claude_code", help="whose hook payload this is")
    s.set_defaults(fn=cmd_hook)

    s = sub.add_parser("finish", help="the check an ended session owes; the session-end hook starts this in the background")
    s.add_argument("name", help="the session's directory under `ending/` in the ledger directory")
    s.set_defaults(fn=cmd_finish)

    sub.add_parser("gate", help="run the validity engine and persist rung changes").set_defaults(fn=cmd_gate)

    s = sub.add_parser("mine", help="propose candidates from the events of a session no miner has covered yet")
    s.add_argument("session_id")
    s.add_argument("--force", action="store_true", help="mine the whole session again")
    s.set_defaults(fn=cmd_mine)

    sub.add_parser("export-skills", help="write SKILL.md files for L2/L3 procedures").set_defaults(
        fn=cmd_export_skills
    )

    s = sub.add_parser("metrics", help="compute the C6 counters from the ledger")
    s.add_argument("--write", action="store_true", help="also write the daily metrics JSON file")
    s.set_defaults(fn=cmd_metrics)

    sub.add_parser("status", help="list records by rung").set_defaults(fn=cmd_status)

    s = sub.add_parser("explain", help="rung history, scope and evidence of one record")
    s.add_argument("record_id")
    s.set_defaults(fn=cmd_explain)

    s = sub.add_parser("graph", help="the ledger as typed nodes and edges, as JSON")
    s.add_argument("--record", help="only this record's neighborhood")
    s.add_argument("--depth", type=int, default=1, help="edges to follow from --record (default 1)")
    s.add_argument(
        "--trace", action="store_true", help="check that every delivered record traces to evidence; exit 1 if not"
    )
    s.set_defaults(fn=cmd_graph)

    s = sub.add_parser("confirm", help="user confirm: strong grounding (and override) for a record")
    s.add_argument("record_id")
    s.set_defaults(fn=cmd_verdict)

    s = sub.add_parser("reject", help="user reject: withdraw a record and what depends on it")
    s.add_argument("record_id")
    s.add_argument("reason")
    s.set_defaults(fn=cmd_verdict)

    s = sub.add_parser("rkm", help="a typed amendment or verdict, e.g. `rka-memory rkm update r_x toolchain=pip new text`")
    # Everything after `rkm` is the user's text, words that look like options included.
    s.add_argument("words", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_rkm, show_help=s.print_help)

    s = sub.add_parser("tests", help="`tests pin`: make the tests you wrote your check; `tests status`: the pin and what differs from it")
    s.add_argument("action", choices=["pin", "status"])
    s.add_argument("paths", nargs="*", help="pin only the test files under these project-relative paths (configuration is always pinned)")
    s.add_argument("--cwd", default=".")
    s.add_argument("--include-agent-written", action="store_true", help="also pin files an agent session wrote and you have not changed")
    s.set_defaults(fn=cmd_tests)

    s = sub.add_parser("review", help="file claims awaiting your confirm or reject; the agent does not see them")
    s.add_argument("--json", action="store_true", help="print the list as JSON")
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("impact", help="what rejecting a record would withdraw, withhold and keep; records nothing")
    s.add_argument("record_id")
    s.set_defaults(fn=cmd_impact)

    s = sub.add_parser("packet", help="preview the packet a session in CWD would receive")
    s.add_argument("--cwd", default=".")
    s.add_argument("--model", default=None)
    s.add_argument("--arm", choices=sorted(ARMS), default=None)
    s.set_defaults(fn=cmd_packet)

    s = sub.add_parser("replay", help="rebuild the projection from the ledger alone")
    s.add_argument("--session", default=None, help="print one session's events")
    s.set_defaults(fn=cmd_replay)

    sub.add_parser("sync", help="push unsynced ledger events into RKA Core").set_defaults(fn=cmd_sync)
    sub.add_parser("pull", help="rebuild the local ledger from RKA Core").set_defaults(fn=cmd_pull)

    s = sub.add_parser("init", help="create the RKA Core project that stores the ledger, or reconnect to it")
    which = s.add_mutually_exclusive_group()
    which.add_argument("--name", default="rka-memory ledger")
    which.add_argument("--project-id", default=None, help="use this project, which an earlier `rka-memory init` made")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("install-hooks", help="add rka-memory hooks to a Claude Code settings file")
    s.add_argument("--settings", default="~/.claude/settings.json")
    s.add_argument("--command-path", default="rka-memory", help="how hooks should invoke rka-memory")
    s.add_argument("--uninstall", action="store_true")
    s.add_argument(
        "--harden",
        action="store_true",
        help="also deny the agent write access to the ledger and the installed code (permission rule + OS bash sandbox)",
    )
    s.add_argument("--allow-editable", action="store_true", help="tests only: harden an editable install anyway")
    s.set_defaults(fn=cmd_install_hooks)

    s = sub.add_parser("skills", help="L3 skills valid for a session (for harness plugins)")
    s.add_argument("--session", default=None)
    s.add_argument("--cwd", default=".")
    s.set_defaults(fn=cmd_skills)

    s = sub.add_parser("jobs", help="periodic gate, skill export, daily metrics and sync")
    s.add_argument("--every", type=float, default=300.0, help="seconds between rounds")
    s.add_argument("--once", action="store_true")
    s.set_defaults(fn=cmd_jobs)

    s = sub.add_parser("mcp", help="run the MCP server (stdio)")
    s.add_argument("--project-from-agent", action="store_true",
                   help="serve the project the agent names, for an agent whose sessions are not recorded (Antigravity)")
    s.set_defaults(fn=cmd_mcp)
    sub.add_parser("doctor", help="whether the memory is working, in counts and times; no record or session content").set_defaults(
        fn=cmd_doctor
    )

    s = sub.add_parser("workload", help="task streams through dsh with a scripted model (docs/WORKLOAD.md)")
    wsub = s.add_subparsers(dest="workload_command", required=True)
    r = wsub.add_parser("run", help="run stream files; exit non-zero if any expectation fails")
    r.add_argument("path", help="a stream file, or a directory of them")
    r.add_argument("--out", default="workload-runs", help="results go to a new timestamped directory here")
    r.add_argument("--dsh", default=None, help="dsh executable (default: $DSH_BIN, then dsh on PATH)")
    r.add_argument(
        "--copy-to", default=None, help="after the run, copy its results here (a host directory whose file modes may not hold)"
    )
    r.add_argument("--only", action="append", default=[], help="run only the stream with this name (repeatable)")
    r.set_defaults(fn=cmd_workload_run)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
