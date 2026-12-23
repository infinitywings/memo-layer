"""rka-memory MCP server (stdio).

Each tool is a thin wrapper over a plain function that takes a `Memory`, so the
behavior is testable without the MCP runtime. The model can call every tool
here, so none of them may write a user signal: confirm and reject only log a
request for the user to give the verdict themselves.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from rka_memory.domain import DELIVERABLE, Actor, Event, Kind, Rung, State
from rka_memory.kernel import views
from rka_memory.service import Memory

MCP_SESSION = "mcp"

Detector = Callable[[Memory], State]


def detect_cwd(memory: Memory) -> State:
    from rka_memory.ledger.state import detect

    return detect(Path.cwd(), memory.cfg)


def bound_session(memory: Memory, session_id: str | None) -> str:
    """The model names the session, so accept only one that is running now;
    anything else is logged under the shared MCP session."""
    if session_id:
        sess = memory.current().sessions.get(session_id)
        if sess is not None and sess.started is not None and sess.ended is None:
            return session_id
    return MCP_SESSION


def packet(
    memory: Memory,
    state: dict[str, Any] | None = None,
    budget_tokens: int | None = None,
    session_id: str | None = None,
    *,
    detect: Detector = detect_cwd,
    project_from_agent: bool = False,
) -> dict[str, Any]:
    """The packet for the state the model describes, except the project, or
    naming another one would read that project's records: it is the one its
    session started in, or else the working directory's. An agent that names
    a third gets an error and no records, since it would take the ones it got
    for its own. `project_from_agent` is the user's setting for a harness
    whose sessions are not recorded and whose server may start anywhere
    (Antigravity): there the agent says which workspace is open."""
    bound = bound_session(memory, session_id)
    here = detect(memory)
    served = here if state is None else State.from_json(state)
    named = str(Path(served.project)) if served.project else None
    project = memory.current().sessions[bound].state.project if bound != MCP_SESSION else None
    if project is None and project_from_agent:
        project = named
    if project is None and named not in (None, here.project):
        return {
            "error": (
                f"nothing was delivered: `state` names the project {named}, and this server runs in {here.project}. "
                f"Pass the `session_id` of the session you run in, or leave `project` out for {here.project}. "
                "For an agent whose sessions are not recorded, the user can start the server with `mcp --project-from-agent`."
            ),
            "project": here.project,
        }
    served = served.with_field("project", project or here.project)
    view = memory.deliver(bound, served, channel="mcp", budget_tokens=budget_tokens, on_trial=bound != MCP_SESSION)
    return {"project": served.project, **view.to_json(), "text": view.render()}


def request_verdict(memory: Memory, record_id: str, verdict: str, reason: str = "") -> dict[str, Any]:
    """Log the agent's request as a model JUDGMENT and hand the verdict to the user."""
    if record_id not in memory.current().records:
        return {"error": f"unknown record {record_id}"}
    ev = Event.new(
        Kind.JUDGMENT,
        Actor.MODEL,
        MCP_SESSION,
        {"target": "verdict_request", "record_id": record_id, "verdict": verdict, "reason": reason, "judge": "model"},
    )
    memory.append(ev)
    command = f"rkm {verdict} {record_id}" + (f" {reason}" if reason else "")
    return {
        "requested": verdict,
        "record_id": record_id,
        "event_id": ev.id,
        "message": (
            f"rka-memory does not take verdicts from the agent. Ask the user to type `{command}` "
            "as their next prompt if they agree; only that counts."
        ),
    }


def explain(memory: Memory, record_id: str) -> dict[str, Any]:
    """One record's label and evidence. Other records appear by id and rung
    only. The agent reads this, and words inside a note that nobody confirmed
    can undo any mark put on it (docs/E17.md). So of a record that is not in
    force the agent gets its label and never its text."""
    if record_id not in memory.current().records:
        return {"error": f"unknown record {record_id}"}
    found = memory.explain(record_id)
    if Rung(found["rung"]) in DELIVERABLE:
        world = memory.current()
        rec = world.records[record_id]
        own = views.on_its_own(rec, world, memory.cfg)
        # The line as packets show it. The rest of what a model proposed, the user was not shown when they confirmed it.
        return {
            "text": own[1] if own else views.sourced(rec, world, memory.labels(world), memory.cfg),
            **({"section": own[0]} if own else {}),
            "kind": rec.spec.kind.value,
            "steps": [{"tool": views.code(s.tool), "match": views.code(s.match)} for s in rec.spec.steps],
            **{k: v for k, v in found.items() if k != "record"},
            "acceptance_check": views.code(rec.spec.acceptance_check) if rec.spec.acceptance_check else None,
        }
    notice = (
        f"NOT IN FORCE ({found['rung']}: {found['reason']}). Its text is withheld from agents. "
        f"The user can read it with `rka-memory explain {record_id}` in a terminal, and decides on it."
    )
    return {"notice": notice, "record_id": record_id, "rung": found["rung"], "reason": found["reason"]}


def state_report(memory: Memory, session_id: str | None = None, *, detect: Detector = detect_cwd) -> dict[str, Any]:
    out: dict[str, Any] = {"detected": detect(memory).to_json()}
    if session_id is not None:
        sess = memory.current().sessions.get(session_id)
        out["session"] = sess.state.to_json() if sess else None
    return out


def build_server(open_memory: Callable[[], Memory] = Memory.open, project_from_agent: bool = False) -> FastMCP:
    server = FastMCP("rka-memory")

    @server.tool()
    def memory_packet(
        state: dict[str, Any] | None = None, budget_tokens: int | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        """What is in force for the current state: what the user's own tests and check reported
        (lines with a `section`: a change has to meet them, unless the user's request says the
        opposite), and notes, each with its source. Only if the
        user switched trials on, and with a `session_id`, also those being tested, which
        nobody has confirmed; their source says so.

        `state` holds task_class, toolchain, model_id, user_context; omit it to use
        the state detected from the working directory. Fields left out of a given state
        count as unknown. The project is your session's, or without `session_id` the one
        this server runs in; naming another in `state` is an error, unless the user set the
        server up to take it from you. The reply's `project` says which was served. The
        delivery is logged.
        """
        return packet(open_memory(), state, budget_tokens, session_id, detect=detect_cwd, project_from_agent=project_from_agent)

    @server.tool()
    def memory_confirm(record_id: str) -> dict[str, Any]:
        """Ask the user to confirm a record. The agent cannot confirm records itself."""
        return request_verdict(open_memory(), record_id, "confirm")

    @server.tool()
    def memory_reject(record_id: str, reason: str) -> dict[str, Any]:
        """Ask the user to reject a record that looks wrong. The agent cannot reject records itself."""
        return request_verdict(open_memory(), record_id, "reject", reason)

    @server.tool()
    def memory_explain(record_id: str) -> dict[str, Any]:
        """Label and its reason, scope, evidence and deliveries of one record. Of one that
        is not in force only the label and its reason."""
        return explain(open_memory(), record_id)

    @server.tool()
    def memory_state(session_id: str | None = None) -> dict[str, Any]:
        """The state detected for the working directory and, given a session id, the state recorded for that session."""
        return state_report(open_memory(), session_id)

    return server


def main(project_from_agent: bool = False) -> None:
    build_server(project_from_agent=project_from_agent).run()
