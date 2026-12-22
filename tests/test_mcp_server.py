import asyncio
from dataclasses import replace

import pytest

from ledger_builder import Ledger
from rka_memory.domain import Actor, Event, FieldConstraint, Kind, Scope, State
from rka_memory.mcp import server

UV = dict(project="/p/app", toolchain="uv", task_class="coding", model_id="m1", user_context="default")


@pytest.fixture
def gated(memory):
    memory.cfg = replace(memory.cfg, arms=("gated",))
    lg = Ledger()
    lg.start("s1", **UV)
    ok1 = lg.test("s1", True)
    lg.propose("s1", "r_val", scope=Scope(project=FieldConstraint(frozenset({"/p/app"}))), content="Use uv run pytest")
    lg.link("r_val", ok1)
    lg.confirm("s1", "r_val")
    lg.start("s2", **UV)
    lg.link("r_val", lg.exit("s2", 0))
    ok3 = lg.test("s2", True)
    lg.propose("s2", "r_hint", content="Ruff may be configured")
    lg.link("r_hint", ok3)
    lg.start("s9", **UV)
    memory.append(*lg.events)
    memory.gate(now=lg.clock)
    return memory


def verdicts(memory, record_id):
    typed = (Kind.USER_CONFIRM, Kind.USER_REJECT)
    return [e.kind for e in memory.ledger.read() if e.kind in typed and e.payload["record_id"] == record_id]


def test_memory_confirm_logs_a_model_judgment_and_never_a_user_confirm(gated):
    before = gated.world().records["r_hint"].rung

    out = server.request_verdict(gated, "r_hint", "confirm")
    gated.gate()

    judgment = gated.world().events[out["event_id"]]
    assert (judgment.kind, judgment.actor) == (Kind.JUDGMENT, Actor.MODEL)
    assert judgment.payload == {
        "target": "verdict_request",
        "record_id": "r_hint",
        "verdict": "confirm",
        "reason": "",
        "judge": "model",
    }
    assert "`rkm confirm r_hint`" in out["message"]
    assert verdicts(gated, "r_hint") == []
    assert gated.world().records["r_hint"].rung == before


def test_memory_reject_asks_the_user_and_leaves_the_record_valid(gated):
    out = server.request_verdict(gated, "r_val", "reject", "wrong runner")
    gated.gate()

    assert "`rkm reject r_val wrong runner`" in out["message"]
    assert verdicts(gated, "r_val") == [Kind.USER_CONFIRM]
    assert gated.world().records["r_val"].rung.value == "L2"
    assert server.request_verdict(gated, "r_nope", "confirm") == {"error": "unknown record r_nope"}


def test_memory_packet_delivers_valid_records_and_logs_the_delivery(gated):
    out = server.packet(gated, state=UV, session_id="s9")

    assert [r["record_id"] for r in out["core"]] == ["r_val"]
    assert (out["arm"], out["omitted"]) == ("gated", [])
    assert '- [r_val] Note: "Use uv run pytest" (Source: the user confirmed it.)' in out["text"]
    delivery = gated.world().deliveries[-1]
    assert (delivery.event.session_id, delivery.channel, delivery.record_ids) == ("s9", "mcp", ("r_val",))


def test_memory_packet_defaults_to_the_detected_state(gated):
    elsewhere = server.packet(gated, detect=lambda m: State(**{**UV, "project": "/p/other"}))
    here = server.packet(gated, detect=lambda m: State(**UV))

    assert (elsewhere["core"], [r["record_id"] for r in here["core"]]) == ([], ["r_val"])
    assert gated.world().deliveries[-1].event.session_id == "mcp"


def test_no_tool_delivers_records_that_are_not_yet_validated(gated):
    out = server.packet(gated, state=UV, session_id="s9")

    assert "r_hint" not in out["text"]
    assert not hasattr(server, "hints")


def test_memory_explain_and_state(gated):
    explained = server.explain(gated, "r_val")
    assert (explained["rung"], explained["reason"]) == ("L2", "user confirmed")
    assert server.explain(gated, "r_nope") == {"error": "unknown record r_nope"}
    report = server.state_report(gated, "s1", detect=lambda m: State(project="/p/here"))
    assert report == {
        "detected": {
            "task_class": None,
            "project": "/p/here",
            "toolchain": None,
            "model_id": None,
            "user_context": None,
        },
        "session": UV,
    }


def test_server_registers_exactly_the_five_memory_tools():
    tools = asyncio.run(server.build_server().list_tools())
    assert sorted(t.name for t in tools) == [
        "memory_confirm",
        "memory_explain",
        "memory_packet",
        "memory_reject",
        "memory_state",
    ]


def test_a_session_id_the_model_names_counts_only_while_that_session_runs(gated):
    server.packet(gated, state=UV, session_id="s9")
    gated.append(Event.new(Kind.SESSION_END, Actor.RUNNER, "s9", {}))
    server.packet(gated, state=UV, session_id="s9", detect=lambda m: State(**UV))
    server.packet(gated, state=UV, session_id="made-up", detect=lambda m: State(**UV))
    assert [d.event.session_id for d in gated.world().deliveries[-3:]] == ["s9", "mcp", "mcp"]
