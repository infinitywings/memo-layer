"""RKA Core as the durable store: push ledger events as journal notes, pull them back.

Each event becomes one `type=log` note whose content is the event's canonical
JSON and whose `request_id` is the event id, so Core replays the original note
when an event is sent twice. Core orders notes by a creation time with
one-second resolution, so each note also carries an `rkm-seq:<n>` tag that
counts up in ledger order; `pull` restores that order from it. An event sent
after the ones that follow it in the ledger gets a fraction between its
neighbors' numbers (`19/2`), since a note's tags cannot be changed later.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import httpx
import yaml

from rka_memory import config as config_mod
from rka_memory.config import Config
from rka_memory.domain import Event, canonical_json, clock_now
from rka_memory.service import Memory

# The description `init` gives the project it creates, and the sign that a
# project is rka-memory's own: Core never changes a description afterwards.
LEDGER_PROJECT = "rka-memory event ledger"
TAG = "rka-memory"
SEQ_TAG = "rkm-seq:"
SEQ = re.compile(r"-?\d+(/[1-9]\d*)?")
UNNUMBERED = Fraction(2**63)  # sorts a note without a number after the others
PAGE_SIZE = 200


class CoreError(RuntimeError):
    pass


@dataclass(frozen=True)
class SyncResult:
    """`sent` counts events Core now holds from this run, new or there before."""

    project_id: str
    sent: int
    duplicates_skipped: int
    cursor: int

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PullResult:
    project_id: str
    pulled: int
    skipped: int
    path: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _client(cfg: Config) -> httpx.Client:
    return httpx.Client(base_url=cfg.core_url, timeout=30)


def _request(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    try:
        return client.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        raise CoreError(f"cannot reach RKA Core at {client.base_url}: {exc}") from exc


def _ok(resp: httpx.Response, what: str) -> httpx.Response:
    if resp.status_code >= 400:
        raise CoreError(f"{what} failed: HTTP {resp.status_code}: {resp.text[:300]}")
    return resp


def _json(resp: httpx.Response, what: str) -> Any:
    try:
        return _ok(resp, what).json()
    except ValueError as exc:
        raise CoreError(f"{what} failed: {resp.url} did not answer as RKA Core does") from exc


def _project_id(cfg: Config) -> str:
    if not cfg.core_project_id:
        raise CoreError("no RKA Core project configured: run `rka-memory init` first")
    return cfg.core_project_id


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _ledger_project(client: httpx.Client, project_id: str) -> dict[str, Any]:
    """The Core project, if rka-memory made it. Core also holds the user's
    research projects, and a mistyped or copied id would write the log into
    one of them, so an id in the config is not enough to push to it."""
    projects = _json(_request(client, "GET", "/api/projects"), "list projects")
    project = next((p for p in projects if p["id"] == project_id), None)
    if project is not None and project.get("description") == LEDGER_PROJECT:
        return project
    why = f"has no project {project_id}" if project is None else f"project {project_id} ({project['name']!r}) was not made by rka-memory"
    raise CoreError(
        f"RKA Core {why}, so nothing was written. For a project of the log's own, "
        f"run `rka-memory init` with no core.project_id in {config_mod.user_config_path()}"
    )


def _child(node: yaml.Node | None, key: str) -> yaml.Node | None:
    """The value under `key`, the last one when it is given twice, as the YAML loader takes it."""
    pairs = node.value if isinstance(node, yaml.MappingNode) else ()
    return next((value for name, value in reversed(pairs) if name.value == key), None)


def _with_project_id(text: str, project_id: str) -> str:
    """The user's config with `core.project_id` set and every other character,
    comments included, as it was: dumping the parsed file would drop them."""
    wanted = yaml.safe_load(text) or {}
    wanted = {**wanted, "core": {**(wanted.get("core") or {}), "project_id": project_id}}
    value = project_id if re.fullmatch(r"prj_\w+", project_id) else json.dumps(project_id)
    core = _child(yaml.compose(text), "core")
    old = _child(core, "project_id")
    if old is None and isinstance(core, yaml.MappingNode) and core.value:
        first = core.value[0][0].start_mark
        at = end = first.index
        new = f"project_id: {value}" + (", " if core.flow_style else "\n" + " " * first.column)
    elif core is not None:
        spot = old or core
        at, end = spot.start_mark.index, spot.end_mark.index
        new = ("" if text[at - 1].isspace() else " ") + (value if old else f"{{project_id: {value}}}")
    else:
        at = end = len(text)
        new = ("\n" if text and not text.endswith("\n") else "") + f"core:\n  project_id: {value}\n"
    edited = text[:at] + new + text[end:]
    try:
        kept = yaml.safe_load(edited) == wanted
    except yaml.YAMLError:
        kept = False
    if not kept:
        raise CoreError(f"cannot edit {config_mod.user_config_path()} in place: write project_id under `core:` there by hand")
    return edited


def init_project(memory: Memory, name: str, project_id: str | None = None) -> dict[str, Any]:
    """Record in the user config the Core project that stores the log: a new
    one, or with `project_id` one that rka-memory made before, as on a second
    machine. A config that names a project keeps it unless the user names
    another, since a re-pointed config splits the log over two projects."""
    path = config_mod.user_config_path()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if project_id is None and memory.cfg.core_project_id:
        raise CoreError(
            f"{path} already stores the log in RKA Core project {memory.cfg.core_project_id}; nothing was changed. "
            "`rka-memory init --project-id <id>` moves it to another project that rka-memory made"
        )
    # Before anything is created: a config that cannot be edited must not leave a project behind.
    _with_project_id(text, project_id or "prj_new")
    with _client(memory.cfg) as client:
        if project_id is not None:
            project = _ledger_project(client, project_id)
        else:
            resp = _request(client, "POST", "/api/projects", json={"name": name, "description": LEDGER_PROJECT})
            if resp.status_code == 409:
                raise CoreError(
                    f"RKA Core already has a project named {name!r}. If it holds your log, `rka-memory init --project-id <id>` "
                    "uses it; else give this one another name with --name"
                )
            project = _json(resp, "create project")
    _write_text(path.resolve(), _with_project_id(text, project["id"]))
    return project


def note_for(event: Event, seq: int | Fraction) -> dict[str, Any]:
    number = f"{int(seq):012d}" if seq == int(seq) else str(seq)
    return {
        "content": canonical_json(event.to_json()),
        "type": "log",
        "source": "executor",
        "summary": f"{event.kind.value} by {event.actor.value}",
        "tags": [TAG, f"rkm-kind:{event.kind.value}", f"rkm-session:{event.session_id}", f"{SEQ_TAG}{number}"],
        "request_id": event.id,
    }


def _cursor_path(cfg: Config) -> Path:
    return cfg.ledger_dir / "core_cursor.json"


def _failed_path(cfg: Config) -> Path:
    return cfg.ledger_dir / "core_sync_failed"


def last_failure(cfg: Config) -> str | None:
    """When the last sync failed, or None when it worked. A session's end syncs
    in the background, where nobody reads what it says."""
    path = _failed_path(cfg)
    return path.read_text().strip() if path.is_file() else None


def _resume(cfg: Config, project_id: str, events: list[Event]) -> tuple[int, int | None]:
    """Where in the log to go on from, and the last `rkm-seq` used. The last
    event sent is found by its id, because a line the user took out by hand
    moves every position after it. When that event is gone, or the cursor is of
    the older kind that held a position, there is no such number: what to send
    is then read from what Core holds."""
    try:
        data = json.loads(_cursor_path(cfg).read_text())
        last, seq = data["event_id"], int(data["seq"])
        if data["project_id"] == project_id:
            return next(i for i, ev in enumerate(events) if ev.id == last) + 1, seq
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        pass
    return 0, None


def _write_cursor(cfg: Config, project_id: str, event_id: str, seq: int) -> None:
    _write_text(_cursor_path(cfg), json.dumps({"project_id": project_id, "event_id": event_id, "seq": seq}))


def _numbers(events: list[Event], held: Mapping[str, Fraction], last: int | None) -> dict[str, Fraction]:
    """An `rkm-seq` for each event Core lacks, so that Core's order is the
    log's. New events count on from `last`, or from the highest number in Core,
    whose event may be one the user took out of the log. Events that stand
    before one Core holds, as those do that 0.1.1 left behind after a hand
    edit, go between it and the next lower number: put at the end, a confirm
    would come after the reject that answered it."""
    taken = sorted(n for n in held.values() if n != UNNUMBERED)
    numbers: dict[str, Fraction] = {}
    waiting: dict[str, int] = {}  # by position in `events`
    passed: Fraction | None = None  # the highest number so far
    start = -1
    for position, event_id in enumerate(ev.id for ev in events):
        if event_id not in held:
            if event_id not in numbers:
                waiting.setdefault(event_id, position)
            continue
        here = held[event_id]
        if here == UNNUMBERED or (passed is not None and here <= passed):
            continue
        at = bisect_left(taken, here)
        below = taken[at - 1] if at else here - 1
        numbers |= {e: below + (here - below) * n / (len(waiting) + 1) for n, e in enumerate(waiting, 1)}
        waiting, passed, start = {}, here, position
    if last is None:
        last = math.floor(taken[-1]) if taken else -1
    return numbers | {e: Fraction(last + position - start) for e, position in waiting.items()}


def _push(client: httpx.Client, project_id: str, note: dict[str, Any]) -> bool:
    """Create the note. A 409 means Core holds this request id with other tags,
    as after re-syncing a pulled ledger; that is fine only if the event
    matches. False when Core holds a different event under this id."""
    headers = {"X-RKA-Project": project_id}
    resp = _request(client, "POST", "/api/notes", json=note, headers=headers)
    if resp.status_code != 409:
        _ok(resp, f"push {note['request_id']}")
        return True
    what = f"read receipt {note['request_id']}"
    receipt = _json(_request(client, "GET", f"/api/notes/write-receipts/{note['request_id']}", headers=headers), what)
    return receipt["entry"]["content"] == note["content"]


def sync(memory: Memory) -> SyncResult:
    """Push the ledger events Core lacks, and note for `doctor` when that fails."""
    project_id = _project_id(memory.cfg)
    try:
        result = _sync(memory, project_id)
    except Exception:
        _write_text(_failed_path(memory.cfg), clock_now().isoformat())
        raise
    _failed_path(memory.cfg).unlink(missing_ok=True)
    return result


def _sync(memory: Memory, project_id: str) -> SyncResult:
    """The cursor advances after each event. Without a usable one, the events
    Core holds are read first and only the others sent; the cursor is written
    when all are through, so a run that breaks off starts from Core's state
    again. An event that Core holds in another form, as when the user edited
    its line after it was sent, is named in an error once the rest is through,
    so it cannot stop the events after it."""
    cfg = memory.cfg
    events = memory.ledger.read()
    cursor, last = _resume(cfg, project_id, events)
    seen = {ev.id for ev in events[:cursor]}
    sent = duplicates = 0
    differ: list[str] = []
    held: dict[str, tuple[Fraction, Event]] = {}
    with _client(cfg) as client:
        if any(ev.id not in seen for ev in events[cursor:]):
            _ledger_project(client, project_id)
            if last is None:
                held, _ = _stored(client, project_id, PAGE_SIZE)
        numbers = _numbers(events[cursor:], {event_id: n for event_id, (n, _) in held.items()}, last)
        newest = None
        for ev in events[cursor:]:
            if ev.id in seen:
                duplicates += 1
                continue
            seen.add(ev.id)
            newest = ev.id
            if ev.id in held:
                same = canonical_json(held[ev.id][1].to_json()) == canonical_json(ev.to_json())
            else:
                same = _push(client, project_id, note_for(ev, numbers[ev.id]))
            if same:
                sent += 1
            else:
                differ.append(ev.id)
            if last is not None:
                _write_cursor(cfg, project_id, ev.id, int(numbers[ev.id]))
    if last is None and newest is not None:
        used = [n for n in (*numbers.values(), *(n for n, _ in held.values())) if n != UNNUMBERED]
        _write_cursor(cfg, project_id, newest, math.floor(max(used, default=0)))
    if differ:
        raise CoreError(f"Core holds a different event under {', '.join(differ[:3])} ({len(differ)} in all); it keeps its own. {sent} others were sent")
    return SyncResult(project_id, sent, duplicates, len(events))


def _parse_note(note: dict[str, Any]) -> tuple[Fraction, Event] | None:
    try:
        event = Event.from_json(json.loads(note["content"]))
    except (KeyError, TypeError, ValueError):
        return None
    seqs = [t[len(SEQ_TAG) :] for t in note.get("tags") or () if t.startswith(SEQ_TAG)]
    return Fraction(seqs[0]) if seqs and SEQ.fullmatch(seqs[0]) else UNNUMBERED, event


def _stored(client: httpx.Client, project_id: str, page_size: int) -> tuple[dict[str, tuple[Fraction, Event]], int]:
    """The events the project holds, by id and with their `rkm-seq`, and how many notes hold none."""
    found: dict[str, tuple[Fraction, Event]] = {}
    skipped = offset = 0
    while True:
        resp = _request(
            client,
            "GET",
            "/api/notes",
            params={"tags": [TAG], "limit": page_size, "offset": offset, "hide_superseded": "false"},
            headers={"X-RKA-Project": project_id},
        )
        notes = _json(resp, "list notes")
        for note in notes:
            parsed = _parse_note(note)
            if parsed is None:
                skipped += 1
            else:
                found.setdefault(parsed[1].id, parsed)
        if len(notes) < page_size:
            return found, skipped
        offset += page_size


def pull(memory: Memory, *, page_size: int = PAGE_SIZE) -> PullResult:
    """Rebuild the ledger from Core into ledger.pulled.jsonl; ledger.jsonl is never touched."""
    cfg = memory.cfg
    project_id = _project_id(cfg)
    with _client(cfg) as client:
        found, skipped = _stored(client, project_id, page_size)
    ordered = sorted(found.values(), key=lambda p: (p[0], p[1].ts))
    path = cfg.ledger_dir / "ledger.pulled.jsonl"
    _write_text(path, "".join(json.dumps(ev.to_json(), ensure_ascii=False) + "\n" for _, ev in ordered))
    return PullResult(project_id, len(ordered), skipped, str(path))
