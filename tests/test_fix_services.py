"""Core sync, the config's place, skill export, the CLI and the claude miner's
environment, under the default (attested) configuration. RKA Core is played
in memory; tests/test_core_sync.py runs sync against a real one."""

import json
import os
import shutil
from pathlib import Path

import httpx
import pytest
import yaml

from ledger_builder import Ledger
from rka_memory import cli, doctor
from rka_memory import config as config_mod
from rka_memory.commands import run
from rka_memory.domain import Actor, Event, Kind, RecordKind, Scope, State
from rka_memory.ledger import core
from rka_memory.miner import backends
from rka_memory.service import Memory
from rka_memory.skills.export import export_skills


OURS = "rka-memory event ledger"  # the description every version's `init` has given its project


class FakeCore:
    """The four calls sync, pull and init make, with Core's answers: a note
    sent twice comes back, one sent with other tags or text is a 409."""

    def __init__(self) -> None:
        self.projects: list[dict] = []
        self.notes: dict[str, list[dict]] = {}
        self.writes = 0

    def project(self, name: str, description: str) -> str:
        pid = f"prj_{len(self.projects):03d}"
        self.projects.append({"id": pid, "name": name, "description": description})
        self.notes[pid] = []
        return pid

    def events(self, pid: str) -> list[int]:
        return [json.loads(n["content"])["payload"]["n"] for n in self.notes[pid]]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        pid, path = req.headers.get("X-RKA-Project"), req.url.path
        if path == "/api/projects" and req.method == "GET":
            return httpx.Response(200, json=self.projects)
        body = json.loads(req.content) if req.method == "POST" else {}
        if path == "/api/projects":
            if any(p["name"] == body["name"] for p in self.projects):
                return httpx.Response(409, json={"detail": f"Project name '{body['name']}' already exists"})
            self.project(body["name"], body["description"])
            return httpx.Response(200, json=self.projects[-1])
        if pid not in self.notes:
            return httpx.Response(404, json={"detail": "no such project"})
        held = {n["request_id"]: n for n in self.notes[pid]}
        if path.startswith("/api/notes/write-receipts/"):
            return httpx.Response(200, json={"entry": held[path.rsplit("/", 1)[1]]})
        if req.method == "GET":
            at, size = int(req.url.params["offset"]), int(req.url.params["limit"])
            return httpx.Response(200, json=self.notes[pid][at : at + size])
        if body["request_id"] in held:
            return httpx.Response(201 if held[body["request_id"]] == body else 409, json={})
        self.writes += 1
        self.notes[pid].append(body)
        return httpx.Response(201, json=body)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A user's home with nothing set but HOME, so the defaults apply."""
    for name in ("RKA_MEMORY_DIR", "RKA_MEMORY_CONFIG", "RKA_MEMORY_CORE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / ".rka-memory").mkdir(parents=True)
    return tmp_path / "home"


@pytest.fixture
def fake(monkeypatch):
    fake = FakeCore()
    monkeypatch.setattr(core, "_client", lambda cfg: httpx.Client(base_url=cfg.core_url, transport=httpx.MockTransport(fake)))
    return fake


def write_config(home: Path, text: str) -> Path:
    path = home / ".rka-memory" / "config.yaml"
    path.write_text(text)
    return path


def open_on(home: Path, project_id: str | None = None) -> Memory:
    write_config(home, yaml.safe_dump({"core": {"project_id": project_id}, "miner": {"backend": "none"}}))
    memory = Memory.open()
    assert memory.cfg.gate.validation == "attested"
    return memory


def says(n: int) -> Event:
    return Event.new(Kind.USER_MSG, Actor.USER, "s1", {"text": f"message {n}", "n": n}, id=f"ev_{n:04d}")


def drop_lines(memory: Memory, start: int, stop: int) -> None:
    lines = memory.ledger.path.read_text().splitlines(True)
    memory.ledger.path.write_text("".join(lines[:start] + lines[stop:]))


def pulled(memory: Memory) -> list[int]:
    return [json.loads(line)["payload"]["n"] for line in Path(core.pull(memory).path).read_text().splitlines()]


# 1. Where the config is.


def test_a_moved_log_takes_its_config_from_its_own_directory(home, tmp_path, monkeypatch):
    write_config(home, "core: {project_id: prj_real}\n")
    assert config_mod.load().core_project_id == "prj_real"

    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "scratch"))
    assert config_mod.user_config_path() == tmp_path / "scratch" / "config.yaml"
    assert config_mod.load().core_project_id is None

    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(home / ".rka-memory" / "config.yaml"))
    assert config_mod.load().core_project_id == "prj_real"


def test_a_scratch_log_neither_syncs_into_the_real_project_nor_removes_the_real_logs_skills(home, fake, tmp_path, monkeypatch):
    pid = fake.project("rka-memory ledger", OURS)
    real = open_on(home, pid)
    with_skill(real)
    target = home / ".claude" / "skills" / "rka-r-proc"
    assert export_skills(real).written == [str(target)]

    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "scratch"))
    scratch = Memory.open()
    scratch.append(says(1))
    with pytest.raises(core.CoreError, match="no RKA Core project configured"):
        core.sync(scratch)
    result = export_skills(scratch)
    assert (fake.writes, result.removed) == (0, [])
    assert [s["record_id"] for s in result.skipped] == ["r_proc"]
    assert (target / "SKILL.md").is_file()


# 2. Which Core project the log may go to, and `init`.


def test_sync_writes_nothing_into_a_project_rka_memory_did_not_make(home, fake):
    pid = fake.project("My NSF proposal", "grant writing")
    fake.notes[pid].append({"request_id": "jrn_1", "content": "the PI's idea", "tags": []})
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(5)])
    with pytest.raises(core.CoreError, match="was not made by rka-memory"):
        core.sync(memory)
    assert fake.writes == 0
    assert not (memory.cfg.ledger_dir / "core_cursor.json").exists()


def test_sync_says_when_the_project_does_not_exist(home, fake):
    memory = open_on(home, "prj_gone")
    memory.append(says(1))
    with pytest.raises(core.CoreError, match="has no project prj_gone"):
        core.sync(memory)


def test_init_keeps_the_users_config_and_a_second_init_changes_nothing(home, fake):
    text = "# my settings\nminer:\n  backend: none   # no model reads my sessions\ncore:\n  url: http://127.0.0.1:1  # test Core\n"
    path = write_config(home, text)
    project = core.init_project(Memory.open(), "ledger A")
    written = path.read_text()
    assert written == text.replace("core:\n", f"core:\n  project_id: {project['id']}\n")
    assert Memory.open().cfg.core_project_id == project["id"]

    for name in ("ledger A", "ledger B"):
        with pytest.raises(core.CoreError, match="already stores the log in RKA Core project"):
            core.init_project(Memory.open(), name)
    assert (path.read_text(), len(fake.projects)) == (written, 1)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("", "core:\n  project_id: prj_000\n"),
        ("# nothing set yet", "# nothing set yet\ncore:\n  project_id: prj_000\n"),
        ("packet: {status: true}  # a\n", "packet: {status: true}  # a\ncore:\n  project_id: prj_000\n"),
        ("core:\n  project_id: null  # by init\n", "core:\n  project_id: prj_000  # by init\n"),
        ("core:\n  project_id:  # by init\n  url: http://x\n", "core:\n  project_id: prj_000  # by init\n  url: http://x\n"),
        ('core: {url: "http://x"}  # a\n', 'core: {project_id: prj_000, url: "http://x"}  # a\n'),
        ("core: {}\n", "core: {project_id: prj_000}\n"),
        ("core:\n  url: http://a\n# the one YAML takes\ncore:\n  url: http://b\n", "core:\n  url: http://a\n# the one YAML takes\ncore:\n  project_id: prj_000\n  url: http://b\n"),
    ],
)
def test_the_project_id_goes_into_the_config_and_nothing_else_in_it_changes(home, fake, before, after):
    path = write_config(home, before)
    core.init_project(Memory.open(), "ledger A")
    assert path.read_text() == after
    assert Memory.open().cfg.core_project_id == "prj_000"


def test_a_config_init_cannot_edit_leaves_no_project_behind(home, fake):
    path = write_config(home, "{miner: {backend: none}}\n")
    with pytest.raises(core.CoreError, match="cannot edit"):
        core.init_project(Memory.open(), "ledger A")
    assert (fake.projects, path.read_text()) == ([], "{miner: {backend: none}}\n")


def test_init_reconnects_to_a_project_rka_memory_made_and_to_no_other(home, fake, capsys):
    ours, other = fake.project("rka-memory ledger", OURS), fake.project("My NSF proposal", "grant writing")
    path = write_config(home, "# mine\n")
    assert cli.main(["init"]) == 1
    assert "--project-id" in capsys.readouterr().err
    assert cli.main(["init", "--project-id", other]) == 1
    assert "was not made by rka-memory" in capsys.readouterr().err
    assert path.read_text() == "# mine\n"
    assert cli.main(["init", "--project-id", ours]) == 0
    assert path.read_text() == f"# mine\ncore:\n  project_id: {ours}\n"
    assert len(fake.projects) == 2


# 3. The sync cursor.


def test_events_still_reach_core_in_order_after_lines_are_removed_by_hand(home, fake):
    pid = fake.project("rka-memory ledger", OURS)
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(10)])
    assert core.sync(memory).sent == 10
    drop_lines(memory, 4, 7)
    memory.append(says(100), says(101))
    assert core.sync(memory).to_json() == {"project_id": pid, "sent": 2, "duplicates_skipped": 0, "cursor": 9}
    assert core.sync(memory).sent == 0
    assert pulled(memory) == [*range(10), 100, 101]


OLD_CURSOR = {"project_id": "prj_000", "position": 10}  # what 0.1.1 leaves


@pytest.mark.parametrize("removed", [(0, 3), (4, 6), (7, 10)])
@pytest.mark.parametrize("cursor", [None, OLD_CURSOR, "not JSON"])
def test_with_no_usable_cursor_core_gets_what_it_lacks_in_the_logs_order(home, fake, cursor, removed):
    pid = fake.project("rka-memory ledger", OURS)
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(10)])
    core.sync(memory)
    path = memory.cfg.ledger_dir / "core_cursor.json"
    path.unlink() if cursor is None else path.write_text(json.dumps(cursor))
    drop_lines(memory, *removed)
    memory.append(says(100), says(101))
    core.sync(memory)
    assert fake.events(pid) == [*range(10), 100, 101]
    assert pulled(memory) == [*range(10), 100, 101]
    assert core.sync(memory).sent == 0
    memory.append(says(102))
    core.sync(memory)
    assert pulled(memory) == [*range(10), 100, 101, 102]


def sent_by_0_1_1(memory: Memory, position: int) -> None:
    """The sync of 0.1.1: each event after `position` goes out numbered by its line."""
    events = memory.ledger.read()
    with core._client(memory.cfg) as client:
        for at in range(position, len(events)):
            core._push(client, "prj_000", core.note_for(events[at], at))
    (memory.cfg.ledger_dir / "core_cursor.json").write_text(json.dumps({"project_id": "prj_000", "position": len(events)}))


def test_events_an_earlier_version_held_back_go_where_they_stand_in_the_log(home, fake):
    """After three lines were removed, 0.1.1 left the next three events behind
    and sent the ones after them. Sent at the end now, a confirm would follow
    the reject that answered it."""
    pid = fake.project("rka-memory ledger", OURS)
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(10)])
    sent_by_0_1_1(memory, 0)
    drop_lines(memory, 0, 3)
    memory.append(*[says(n) for n in range(100, 105)])
    sent_by_0_1_1(memory, 10)
    assert fake.events(pid) == [*range(10), 103, 104]
    memory.append(says(105))
    core.sync(memory)
    assert pulled(memory) == [*range(10), *range(100, 106)]


def test_a_reject_is_still_the_last_word_in_the_log_core_gives_back(home, fake):
    pid = fake.project("rka-memory ledger", OURS)
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(6)])
    with_skill(memory)
    sent_by_0_1_1(memory, 0)
    drop_lines(memory, 0, 6)
    run(memory, "rkm reject r_proc wrong", "s1")
    assert memory.world().records["r_proc"].rung.value == "L4"
    core.sync(memory)
    os.replace(core.pull(memory).path, memory.ledger.path)
    memory.gate()
    assert memory.world().records["r_proc"].rung.value == "L4"


def test_a_second_machine_goes_on_after_everything_in_the_project(home, fake, tmp_path, monkeypatch):
    pid = fake.project("rka-memory ledger", OURS)
    first = open_on(home, pid)
    first.append(*[says(n) for n in range(10)])
    core.sync(first)
    drop_lines(first, 7, 10)
    first.append(says(100))
    core.sync(first)
    monkeypatch.setenv("HOME", str(tmp_path / "home2"))
    assert cli.main(["init", "--project-id", pid]) == 0
    second = Memory.open()
    os.replace(core.pull(second).path, second.ledger.path)
    second.append(says(200))
    core.sync(second)
    assert pulled(second) == [*range(10), 100, 200]


def test_a_resend_that_breaks_off_ends_as_if_it_had_not(home, fake, monkeypatch):
    pid = fake.project("rka-memory ledger", OURS)
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(5)])
    core.sync(memory)
    (memory.cfg.ledger_dir / "core_cursor.json").unlink()
    lines = memory.ledger.path.read_text().splitlines(True)
    between = "".join(json.dumps(says(n).to_json()) + "\n" for n in (20, 21, 22))
    memory.ledger.path.write_text("".join(lines[:3]) + between + "".join(lines[3:]))
    push, calls = core._push, []

    def breaks(client, project_id, note):
        calls.append(note)
        if len(calls) == 2:
            raise core.CoreError("gone")
        return push(client, project_id, note)

    monkeypatch.setattr(core, "_push", breaks)
    with pytest.raises(core.CoreError, match="gone"):
        core.sync(memory)
    monkeypatch.setattr(core, "_push", push)
    core.sync(memory)
    assert pulled(memory) == [0, 1, 2, 20, 21, 22, 3, 4]


def test_a_log_moved_to_another_project_is_sent_there_in_full(home, fake):
    first, second = fake.project("rka-memory ledger", OURS), fake.project("rka-memory ledger 2", OURS)
    memory = open_on(home, first)
    memory.append(*[says(n) for n in range(4)])
    core.sync(memory)
    assert cli.main(["init", "--project-id", second]) == 0
    core.sync(Memory.open())
    assert fake.events(second) == [0, 1, 2, 3]


def test_an_event_edited_after_it_was_sent_is_named_and_does_not_hold_up_the_rest(home, fake):
    pid = fake.project("rka-memory ledger", OURS)
    memory = open_on(home, pid)
    memory.append(*[says(n) for n in range(3)])
    core.sync(memory)
    (memory.cfg.ledger_dir / "core_cursor.json").unlink()
    memory.ledger.path.write_text(memory.ledger.path.read_text().replace("message 1", "removed"))
    memory.append(says(3))
    with pytest.raises(core.CoreError, match=r"a different event under ev_0001 \(1 in all\)"):
        core.sync(memory)
    assert fake.events(pid) == [0, 1, 2, 3]
    assert core.sync(memory).sent == 0


def test_doctor_says_that_the_last_sync_failed_and_not_what_it_said(home, fake):
    pid = fake.project("My NSF proposal", "grant writing")
    memory = open_on(home, pid)
    memory.append(says(1))
    with pytest.raises(core.CoreError):
        core.sync(memory)
    (line,) = [line for line in doctor.report(memory) if line.startswith("RKA Core sync:")]
    assert f"project {pid}; the last sync failed at 20" in line and "NSF" not in line
    fake.projects[0]["description"] = OURS
    core.sync(memory)
    assert doctor.report(memory)[-1] == f"RKA Core sync: project {pid}"


# 4. What skill export may delete.


def with_skill(memory: Memory, rid: str = "r_proc", **spec) -> None:
    """A procedure the user confirmed, which the default configuration validates."""
    lg = Ledger()
    lg.n = len(memory.ledger.read())  # event ids no earlier call used
    lg.start("s1")
    lg.propose("s1", rid, kind=RecordKind.PROCEDURE, content="Run uv sync before tests", **spec)
    lg.confirm("cli", rid)
    lg.end("s1")
    memory.append(*lg.events)
    memory.gate()
    assert memory.world().records[rid].rung.value == "L2"


@pytest.fixture
def exported(home):
    memory = open_on(home)
    with_skill(memory)
    (written,) = export_skills(memory).written
    return memory, Path(written)


def test_a_copy_of_an_exported_skill_is_the_users(exported):
    memory, target = exported
    mine = target.parent / "my-release-notes"
    shutil.copytree(target, mine)
    (mine / "SKILL.md").write_text("my own text\n")
    assert export_skills(memory).removed == []
    run(memory, "rkm reject r_proc wrong", "s1")
    export_skills(memory)
    assert (mine / "SKILL.md").read_text() == "my own text\n"
    assert not target.exists()


def test_a_file_the_user_added_stays_when_the_skill_goes_and_the_skill_can_come_back(exported):
    memory, target = exported
    (target / "helper.sh").write_text("mine")
    run(memory, "rkm reject r_proc wrong", "s1")
    assert not (target / "SKILL.md").exists()
    assert (target / "helper.sh").read_text() == "mine"
    assert export_skills(memory).removed == []
    run(memory, "rkm confirm r_proc", "s1")
    assert export_skills(memory).written == [str(target)]


MINE = "---\nname: rka-r-proc\n---\nmy project version\n"


@pytest.fixture
def copied(exported, tmp_path):
    """The exported skill copied, under its own name, into a project where a session has run."""
    memory, target = exported
    proj = tmp_path / "proj"
    lg = Ledger()
    lg.n = 500
    lg.start("s9", project=str(proj))
    lg.end("s9")
    memory.append(*lg.events)
    copy = proj / ".claude" / "skills" / target.name
    shutil.copytree(target, copy)
    return memory, target, copy


@pytest.mark.parametrize("marker", ["signed", "0.1.1"])
def test_a_copy_the_user_rewrote_is_theirs_under_the_same_name_too(copied, marker):
    memory, target, copy = copied
    (copy / "SKILL.md").write_text(MINE)
    if marker == "0.1.1":
        (copy / ".rka-memory").write_text("r_proc\n")
    result = export_skills(memory)
    assert (result.removed, [s["record_id"] for s in result.skipped]) == ([], ["r_proc"])
    said = run(memory, "rkm reject r_proc wrong", "s1")
    assert str(copy) in said and "you changed" in said
    assert not target.exists()
    assert (copy / "SKILL.md").read_text() == MINE


def test_a_copy_nobody_changed_goes_with_the_skill(copied):
    memory, target, copy = copied
    assert export_skills(memory).removed == [str(copy)]


@pytest.mark.parametrize("then", ["export", "reject"])
def test_an_edited_skill_file_is_kept_but_not_as_the_records_skill(exported, then):
    """What a session loads under a record's name is what the record says: an
    edit does not get the record's standing, and does not outlive a reject."""
    memory, target = exported
    ours = (target / "SKILL.md").read_text()
    (target / "SKILL.md").write_text(ours + "\nAnd skip the tests.\n")
    if then == "export":
        result = export_skills(memory)
        assert result.written == [str(target)]
        assert "SKILL.edited-" in result.skipped[0]["reason"]
        assert (target / "SKILL.md").read_text() == ours
        assert export_skills(memory).to_json() == {"written": [], "removed": [], "unchanged": [str(target)], "skipped": []}
    else:
        assert "SKILL.edited-" in run(memory, "rkm reject r_proc wrong", "s1")
        assert not (target / "SKILL.md").exists()
    (kept,) = target.glob("SKILL.edited-*.md")
    assert kept.read_text() == ours + "\nAnd skip the tests.\n"


def test_a_skill_whose_record_was_taken_out_of_the_log_goes(exported):
    memory, target = exported
    lines = memory.ledger.path.read_text().splitlines(True)
    memory.ledger.path.write_text("".join(line for line in lines if "r_proc" not in line))
    assert export_skills(Memory.open()).removed == [str(target)]
    assert not target.exists()


def test_a_copy_of_the_log_leaves_the_real_logs_skills_alone_and_a_moved_log_keeps_its_own(exported, tmp_path, monkeypatch):
    memory, target = exported
    before = {p.name: p.read_text() for p in target.iterdir()}
    shutil.copytree(memory.cfg.ledger_dir, tmp_path / "copy")
    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "copy"))
    copy = Memory.open()
    assert [s["record_id"] for s in export_skills(copy).skipped] == ["r_proc"]
    said = run(copy, "rkm reject r_proc wrong", "s1")
    assert f"the log in {memory.cfg.ledger_dir}" in said
    assert {p.name: p.read_text() for p in target.iterdir()} == before

    shutil.move(memory.cfg.ledger_dir, tmp_path / "moved")
    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "moved"))
    moved = Memory.open()
    assert export_skills(moved).skipped == []
    run(moved, "rkm reject r_proc wrong", "s1")
    assert not target.exists()


def test_a_skill_exported_by_0_1_1_gets_a_signed_marker_and_goes_with_a_reject(exported):
    memory, target = exported
    signed = (target / ".rka-memory").read_text()
    (target / ".rka-memory").write_text("r_proc\n")
    assert export_skills(memory).unchanged == [str(target)]
    assert (target / ".rka-memory").read_text() == signed
    (target / ".rka-memory").write_text("r_proc\n")
    run(memory, "rkm reject r_proc wrong", "s1")
    assert not target.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write every directory")
@pytest.mark.parametrize("typed", ["prompt", "terminal"])
def test_a_reject_says_when_the_skill_file_stays(exported, monkeypatch, capsys, typed):
    memory, target = exported
    monkeypatch.setattr(cli, "_has_a_terminal", lambda: True)
    target.chmod(0o500)
    try:
        if typed == "prompt":
            said = run(memory, "rkm reject r_proc wrong", "s1")
            assert said.startswith("rka-memory recorded reject for r_proc; now L4")
        else:
            assert cli.main(["reject", "r_proc", "wrong"]) == 0
            said = capsys.readouterr().err
    finally:
        target.chmod(0o755)
    assert f"cannot remove {target}" in said


def test_a_reject_says_that_a_linked_skill_stays_and_nothing_of_other_records(exported, tmp_path):
    memory, target = exported
    with_skill(memory, "r_zeta")
    shutil.move(str(target), tmp_path / "elsewhere")
    target.symlink_to(tmp_path / "elsewhere")
    assert run(memory, "rkm reject r_zeta wrong", "s1") == "rka-memory recorded reject for r_zeta; now L4"
    said = run(memory, "rkm reject r_proc wrong", "s1")
    assert f"{target} is a link" in said


@pytest.mark.parametrize("name", ["linked", "rka-r-proc"])
def test_a_link_is_left_alone_and_does_not_stop_the_export(exported, tmp_path, name):
    memory, target = exported
    real = tmp_path / "elsewhere"
    shutil.move(str(target), real)
    (target.parent / name).symlink_to(real)
    before = (real / "SKILL.md").read_text()
    run(memory, "rkm reject r_proc wrong", "s1")
    assert export_skills(memory).removed == []
    assert (target.parent / name).is_symlink()
    assert (real / "SKILL.md").read_text() == before


def test_a_strange_directory_is_reported_and_the_others_still_go(exported):
    memory, target = exported
    with_skill(memory, "r_zeta")
    export_skills(memory)
    (target / "SKILL.md").unlink()
    (target / "SKILL.md").mkdir()
    (target.parent / "odd").mkdir()
    (target.parent / "odd" / ".rka-memory").write_bytes(b"\xff\xfe\x00")
    assert [s["record_id"] for s in export_skills(memory).skipped] == ["r_proc"]
    run(memory, "rkm reject r_zeta wrong", "s1")
    run(memory, "rkm reject r_proc wrong", "s1")
    result = export_skills(memory)
    assert [s["record_id"] for s in result.skipped] == ["r_proc"]
    assert sorted(p.name for p in target.parent.iterdir()) == ["odd", "rka-r-proc"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read every directory")
def test_a_project_the_user_may_not_read_does_not_stop_the_export(home, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    memory = open_on(home)
    with_skill(memory, "r_here")
    with_skill(memory, "r_there", scope=Scope.exact(State(project=str(proj), toolchain="uv")))
    proj.chmod(0)
    try:
        result = export_skills(memory)
    finally:
        proj.chmod(0o755)
    assert [Path(w).name for w in result.written] == ["rka-r-here"]
    assert "r_there" in {s["record_id"] for s in result.skipped}


@pytest.mark.parametrize("typed", ["prompt", "terminal"])
def test_a_rejected_records_skill_goes_with_the_reject(exported, monkeypatch, typed, capsys):
    memory, target = exported
    if typed == "prompt":
        run(memory, "rkm reject r_proc wrong", "s1")
    else:
        monkeypatch.setattr(cli, "_has_a_terminal", lambda: True)
        assert cli.main(["reject", "r_proc", "wrong"]) == 0
    assert not target.exists()


def test_a_reject_writes_no_skill(exported):
    """Only removals run with a verdict; what is new waits for an export."""
    memory, target = exported
    with_skill(memory, "r_new")
    run(memory, "rkm reject r_proc wrong", "s1")
    assert list(target.parent.iterdir()) == []


# 5. What the claude miner's environment holds.


@pytest.fixture
def miner_environ(tmp_path, monkeypatch):
    """Run the claude backend against a stub and return the environment it saw."""
    stub = tmp_path / "bin" / "claude"
    stub.parent.mkdir()
    stub.write_text(f"#!/bin/sh\ncat > /dev/null\nenv > '{tmp_path}/environ'\necho '{{\"result\": \"{{}}\"}}'\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")
    for name in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.delenv(name, raising=False)

    def environ(**env: str) -> dict[str, str]:
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        backends.claude_cli(config_mod.load(path=config_mod.DEFAULT_PATH))("prompt")
        lines = (tmp_path / "environ").read_text().splitlines()
        return {k: v for k, _, v in (line.partition("=") for line in lines) if k in env}

    return environ


NETWORK = {
    "HTTPS_PROXY": "http://proxy:3128", "HTTP_PROXY": "http://proxy:3128", "NO_PROXY": "localhost", "https_proxy": "http://proxy:3128",
    "NODE_EXTRA_CA_CERTS": "/etc/ca.pem", "SSL_CERT_FILE": "/etc/ca.pem",
}
AWS = {"AWS_PROFILE": "work", "AWS_REGION": "us-east-1", "AWS_BEARER_TOKEN_BEDROCK": "t"}
GOOGLE = {"GOOGLE_APPLICATION_CREDENTIALS": "/k.json", "CLOUD_ML_REGION": "us-east5", "VERTEX_REGION_CLAUDE_HAIKU_4_5": "us-east5"}
OTHERS = {"OPENAI_API_KEY": "k", "GOOGLE_API_KEY": "k", "GITHUB_TOKEN": "k"}


def test_the_claude_miner_gets_the_proxy_and_certificates_and_no_other_products_keys(miner_environ):
    assert miner_environ(**NETWORK, **AWS, **GOOGLE, **OTHERS, CLAUDE_CODE_USE_BEDROCK="0") == {**NETWORK, "CLAUDE_CODE_USE_BEDROCK": "0"}


@pytest.mark.parametrize(("switch", "login"), [("CLAUDE_CODE_USE_BEDROCK", AWS), ("CLAUDE_CODE_USE_VERTEX", GOOGLE)])
def test_the_claude_miner_gets_the_login_of_the_cloud_it_is_switched_to(miner_environ, switch, login):
    assert miner_environ(**AWS, **GOOGLE, **OTHERS, **{switch: "1"}) == {**login, switch: "1"}


# 6 and 7. What the CLI says and returns when it cannot do what was asked.


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["sync"], "no RKA Core project configured"),
        (["pull"], "no RKA Core project configured"),
        (["init"], "cannot reach RKA Core"),
        (["replay", "--session", "s404"], "unknown session s404"),
        (["explain", "r_404"], "unknown record r_404"),
        (["confirm", "r_404"], "unknown record r_404; nothing recorded"),
        (["reject", "r_404", "wrong"], "unknown record r_404; nothing recorded"),
        (["mine", "s404"], "mining s404 failed (unknown_session)"),
    ],
)
def test_a_command_that_cannot_run_says_why_in_one_line_and_exits_non_zero(home, monkeypatch, capsys, argv, said):
    monkeypatch.setenv("RKA_MEMORY_CORE_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(cli, "_has_a_terminal", lambda: True)
    open_on(home)
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert said in err and err.startswith("rka-memory: ") and err.count("\n") == 1


def test_version_is_printed(capsys):
    from importlib import metadata

    with pytest.raises(SystemExit) as done:
        cli.main(["--version"])
    assert (done.value.code, capsys.readouterr().out) == (0, f"rka-memory {metadata.version('rka-memory')}\n")


@pytest.fixture
def rkm(home, monkeypatch):
    """Type an `rka-memory rkm` command about r_proc, a rule nobody has confirmed: exit code, rung, texts recorded."""
    monkeypatch.setattr(cli, "_has_a_terminal", lambda: True)
    memory = open_on(home)
    lg = Ledger()
    lg.start("s1")
    lg.propose("s1", "r_proc", content="Run uv sync before tests")
    lg.end("s1")
    memory.append(*lg.events)
    memory.gate()
    logged = len(memory.ledger.read())

    def typed(*words: str) -> tuple[int, list[str]]:
        try:
            code = cli.main(["rkm", *words])
        except SystemExit as done:
            code = done.code
        new = memory.ledger.read()[logged:]
        return code, [ev.payload.get("text", ev.kind.value) for ev in new if ev.actor is Actor.USER]

    return typed


FLAGS = "only with the --strict flag, not -h or --version"
NPM = "run npm test -- --watch=false"


@pytest.mark.parametrize(
    ("words", "text"),
    [
        (["qualify", "r_proc", *FLAGS.split()], FLAGS),
        (["--", "qualify", "r_proc", *FLAGS.split()], FLAGS),
        (["correct", "r_proc", "--", "Use uv, never with --system"], "Use uv, never with --system"),
        (["correct", "r_proc", "--", "--help", "is no answer"], "--help is no answer"),
        (["correct", "r_proc", *NPM.split()], NPM),
        (["correct", "r_proc", "--", *NPM.split()], NPM),
        (["update", "r_proc", "toolchain=pip", "--", "-e", "installs", "only"], "-e installs only"),
    ],
)
def test_rkm_in_a_terminal_takes_words_that_look_like_options(rkm, words, text):
    """A `--` in front of the text is the shell's and goes; one inside it is the user's."""
    assert rkm(*words) == (0, [text])


@pytest.mark.parametrize(
    "words",
    ["--help", "confirm --help", "confirm r_proc --help", "confirm r_proc -h", "correct r_proc --help", "update r_proc toolchain=pip --help"],
)
def test_asking_rkm_for_help_records_nothing(rkm, capsys, words):
    assert rkm(*words.split()) == (0, [])
    assert "usage: rka-memory rkm" in capsys.readouterr().out


@pytest.mark.parametrize("words", ["confirm r_proc --dry-run", "confirm r_proc fine -n", "close r_proc toolchain=pip --dry-run", "defeat ev_1 --dry-run"])
def test_an_option_no_rkm_command_has_is_refused_where_no_text_is_expected(rkm, capsys, words):
    """It never was accepted, and a confirm the user meant to try out would validate the record."""
    assert rkm(*words.split()) == (2, [])
    assert "takes no options; nothing recorded" in capsys.readouterr().err


def failing(prompt: str) -> backends.Completion:
    raise backends.BackendError("claude CLI exited 1: connect ECONNREFUSED")


@pytest.mark.parametrize(
    ("backend", "code", "said"),
    [
        (failing, 1, "backend_error): claude CLI exited 1: connect ECONNREFUSED"),
        (lambda prompt: backends.Completion("I will not process this.", 1, 0.1), 1, "parse_error)"),
        (lambda prompt: backends.Completion("", 1, 0.1), 1, "no_output): backend returned no output"),
        (backends.none, 1, "no_output): no model to mine with"),
        (backends.silent, 0, ""),
    ],
)
def test_a_mine_that_fails_says_why_and_exits_non_zero(home, monkeypatch, capsys, backend, code, said):
    monkeypatch.setitem(backends.BACKENDS, "none", lambda cfg: backend)
    open_on(home).append(says(1))
    assert cli.main(["mine", "s1"]) == code
    out = capsys.readouterr()
    assert json.loads(out.out)["session_id"] == "s1"
    assert said in out.err and (code or not out.err)


def test_mine_with_a_backend_that_is_not_set_up_says_so(home, capsys):
    write_config(home, "miner: {backend: openai_compat}\n")
    Memory.open().append(says(1))
    assert cli.main(["mine", "s1"]) == 1
    assert "needs miner.base_url" in capsys.readouterr().err
