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
        sess = memory.world().sessions.get(session_id)
        if sess is not None and sess.started is not None and sess.ended is None:
            return session_id
    return MCP_SESSION


def _state(memory: Memory, state: dict[str, Any] | None, detect: Detector, session_id: str) -> State:
    """The state to serve. The model may describe it, except the project,
    or naming another one would read that project's records: it is the one
    its session started in, or else the working directory's. Only a server
    running where no session was ever recorded takes the project from
    `state`: a harness without hooks (Antigravity) starts it anywhere, and
    its agent is the only one who can say which workspace is open."""
    here = detect(memory)
    served = here if state is None else State.from_json(state)
    sessions = memory.world().sessions
    bound = sessions.get(session_id)
    if bound is not None and bound.state.project:
        return served.with_field("project", bound.state.project)
    recorded = any(s.started is not None and s.state.project == here.project for s in sessions.values())
    return served.with_field("project", here.project) if recorded else served


def packet(
    memory: Memory,
    state: dict[str, Any] | None = None,
    budget_tokens: int | None = None,
    session_id: str | None = None,
    *,
    detect: Detector = detect_cwd,
) -> dict[str, Any]:
    bound = bound_session(memory, session_id)
    served = _state(memory, state, detect, bound)
    view = memory.deliver(bound, served, channel="mcp", budget_tokens=budget_tokens, on_trial=bound != MCP_SESSION)
    return {"project": served.project, **view.to_json(), "text": view.render()}


def request_verdict(memory: Memory, record_id: str, verdict: str, reason: str = "") -> dict[str, Any]:
    """Log the agent's request as a model JUDGMENT and hand the verdict to the user."""
    if record_id not in memory.world().records:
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
    only. The agent reads this, so a record no packet would deliver as
    validated opens with a notice that it is not."""
    if record_id not in memory.world().records:
        return {"error": f"unknown record {record_id}"}
    found = memory.explain(record_id)
    if Rung(found["rung"]) in DELIVERABLE:
        return found
    notice = (
        f"UNCONFIRMED ({found['rung']}: {found['reason']}). This record is not validated memory. "
        "Do not follow it or present it as what the user wants; the user decides on it."
    )
    return {"notice": notice, **found}


def state_report(memory: Memory, session_id: str | None = None, *, detect: Detector = detect_cwd) -> dict[str, Any]:
    out: dict[str, Any] = {"detected": detect(memory).to_json()}
    if session_id is not None:
        sess = memory.world().sessions.get(session_id)
        out["session"] = sess.state.to_json() if sess else None
    return out


def build_server(open_memory: Callable[[], Memory] = Memory.open) -> FastMCP:
    server = FastMCP("rka-memory")

    @server.tool()
    def memory_packet(
        state: dict[str, Any] | None = None, budget_tokens: int | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        """Validated memory (L2 claims and L3 skills) that applies to the current state.

        `state` holds task_class, toolchain, model_id, user_context; omit it to use
        the state detected from the working directory. Fields left out of a given state
        count as unknown. The project is the one your session runs in, whatever `state`
        names; the reply's `project` says which was served. The delivery is logged.
        """
        return packet(open_memory(), state, budget_tokens, session_id)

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
        """Label and its reason, scope, evidence and deliveries of one record. One that
        is not validated opens with a notice saying so."""
        return explain(open_memory(), record_id)

    @server.tool()
    def memory_state(session_id: str | None = None) -> dict[str, Any]:
        """The state detected for the working directory and, given a session id, the state recorded for that session."""
        return state_report(open_memory(), session_id)

    return server


def main() -> None:
    build_server().run()
