"""Reconcile skill directories with the procedure records at L2 and L3.

Claude Code loads a skill by its description and knows nothing about scope,
so where a skill is written is how its scope is enforced. A skill pinned to
projects goes into each `<project>/.claude/skills`, which Claude Code loads
only in that project; a skill with no project constraint goes into the
global `skills.dir`. A skill auto-loads only at L3 and only when every other
scope field is enforced as well; otherwise it stays user-invocable and the
scope-checked session packet carries it when it applies.

Each exported directory carries a marker file: its record, the log that wrote
it, where, and a hash of the text. Only a real directory named after its
record, which this log wrote, is rewritten or removed, so a user's own skills,
a copy of an exported one that the user changed, and another log's exports are
not touched. What goes is what was written here. A file the user added stays,
with its directory. An edited SKILL.md is kept under another name, since what
loads as a record's skill must be what the record says.
Running the export twice changes nothing the second time.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Collection
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rka_memory.config import Config
from rka_memory.domain import RecordKind, Rung
from rka_memory.kernel import views
from rka_memory.kernel.labels import Labels
from rka_memory.ledger.jsonl import open_private
from rka_memory.skills.gate import skill_name
from rka_memory.world import RecordState, World

if TYPE_CHECKING:
    from rka_memory.service import Memory

MARKER = ".rka-memory"
SKILL = "SKILL.md"
IGNORE = ".gitignore"
IGNORE_TEXT = "*\n"
LOG_ID = "log_id"  # in the log's directory
NAME_PATTERN = re.compile(r"[a-z0-9-]{1,64}")


@dataclass
class ExportResult:
    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "written": self.written,
            "removed": self.removed,
            "unchanged": self.unchanged,
            "skipped": self.skipped,
        }


PROJECT_SKILLS = Path(".claude") / "skills"
# Where Codex reads a repository's skills; written only when `skills.codex_dir` is set.
CODEX_PROJECT_SKILLS = Path(".agents") / "skills"
# Scope fields no skill location can enforce: they vary between sessions of
# the same project, and Claude Code loads skills before anything checks them.
SESSION_FIELDS = ("model_id", "task_class", "user_context")


@dataclass(frozen=True)
class Placement:
    root: Path
    project: str | None
    unenforced: tuple[str, ...]

    def auto_load(self, labels: Labels, rec: RecordState) -> bool:
        return labels.rung(rec.id) is Rung.L3 and not self.unenforced


def _open(constraint) -> bool:
    return constraint.include is None and not constraint.exclude


def placements(rec: RecordState, cfg: Config) -> tuple[list[Placement], list[str]]:
    """Where this skill goes, what scope each location leaves unenforced, and
    why it cannot be written to the other projects it names."""
    from rka_memory.ledger.state import detect

    session_gaps = [f for f in SESSION_FIELDS if not _open(rec.scope.constraint(f))]
    project = rec.scope.project
    toolchain = rec.scope.toolchain
    if project.include is None:
        gaps = session_gaps + (["project"] if project.exclude else []) + ([] if _open(toolchain) else ["toolchain"])
        return [Placement(root, None, tuple(gaps)) for root in _global_roots(cfg)], []
    out, missing = [], []
    for proj in sorted(project.include):
        path = Path(proj)
        gaps = list(session_gaps)
        try:
            if not path.is_absolute() or not path.is_dir():
                missing.append(f"project directory {proj} not found")
                continue
            if not _open(toolchain) and not toolchain.covers(detect(path, cfg).toolchain):
                gaps.append("toolchain")
        except OSError as exc:
            missing.append(f"cannot read project directory {proj}: {_why(exc)}")
            continue
        out.extend(Placement(path / sub, proj, tuple(gaps)) for sub in _project_subdirs(cfg))
    return out, missing


def _global_roots(cfg: Config) -> list[Path]:
    return [cfg.skills_dir] + ([cfg.skills_codex_dir] if cfg.skills_codex_dir else [])


def _project_subdirs(cfg: Config) -> list[Path]:
    return [PROJECT_SKILLS] + ([CODEX_PROJECT_SKILLS] if cfg.skills_codex_dir else [])


def render(rec: RecordState, world: World, labels: Labels, cfg: Config, placement: Placement) -> str:
    return views.skill(rec, world, labels, cfg, auto_load=placement.auto_load(labels, rec), unenforced=placement.unenforced)


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _roots(world: World, cfg: Config) -> list[Path]:
    """Every skills root an export could have written to: the global one and
    each project any procedure or session has named."""
    projects = {p for r in world.records.values() if r.spec.kind is RecordKind.PROCEDURE for p in (r.scope.project.include or ())}
    projects |= {s.state.project for s in world.sessions.values() if s.state.project}
    roots = _global_roots(cfg) + [Path(p) / sub for p in sorted(projects) if Path(p).is_absolute() for sub in _project_subdirs(cfg)]
    return list(dict.fromkeys(roots))


@dataclass(frozen=True)
class Marker:
    """What an export says about itself: the record on the first line and the
    rest as JSON on the second, which 0.1.1 did not write."""

    record_id: str
    log: str = ""
    log_dir: str = ""
    path: str = ""
    sha256: str = ""

    def text(self) -> str:
        rest = asdict(self)
        return f"{rest.pop('record_id')}\n{json.dumps(rest)}\n"


def _marker(target: Path) -> Marker | None:
    """The marker of an export, or None when the directory is not one: it has
    no marker, or it is a copy under another name."""
    path = target / MARKER
    if not path.is_file():
        return None
    record_id, _, rest = path.read_bytes()[:20_000].decode("utf-8", "replace").strip().partition("\n")
    if skill_name(record_id) != target.name:
        return None
    try:
        said = json.loads(rest)
        return Marker(record_id, *(str(said[k]) for k in ("log", "log_dir", "path", "sha256")))
    except (ValueError, KeyError, TypeError):
        return Marker(record_id)


def _log_id(directory: Path) -> tuple[str, str]:
    """The id of the log in a directory and the directory it was given in, or empty."""
    try:
        name, _, given = (directory / LOG_ID).read_text(encoding="utf-8").strip().partition("\n")
    except (OSError, ValueError):
        return "", ""
    return name, given


def _sign(cfg: Config) -> tuple[str, str]:
    """The id this log signs its exports with, and its directory. A copy of the
    directory gets an id of its own while the original is still there: with the
    same one, trying something on a copy would remove the real log's skills. A
    log that was moved keeps its id."""
    here = cfg.ledger_dir.resolve()
    name, given = _log_id(here)
    if given != str(here):
        if not name or _log_id(Path(given))[0] == name:
            name = uuid.uuid4().hex
        tmp = here / f"{LOG_ID}.tmp"
        with open_private(tmp, "w") as fh:  # a file of the log's directory
            fh.write(f"{name}\n{here}\n")
        os.replace(tmp, here / LOG_ID)
    return name, str(here)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _edited(target: Path, mark: Marker) -> bool:
    """Whether SKILL.md is not what an export wrote. Without a hash, from
    0.1.1, only a text that does not name the record any more is known not to be."""
    skill = target / SKILL
    if not skill.is_file():
        return False
    data = skill.read_bytes()
    return _sha(data) != mark.sha256 if mark.sha256 else f"record_id: {mark.record_id}\n".encode() not in data


def _not_ours(target: Path, mark: Marker, log: str, held: bool) -> str:
    """Why this log leaves the export alone, or "". Its own are those it signed,
    and those of a log that is gone, or of 0.1.1, when it holds the record."""
    if mark.log != log:
        if mark.log and _log_id(Path(mark.log_dir))[0] == mark.log:
            return f"{target} was exported by the log in {mark.log_dir}, so it stays"
        if not held:
            by = f"a log that was in {mark.log_dir}" if mark.log else "a log it does not name"
            return f"{target} was exported by {by}, and this one has no {mark.record_id}; delete it yourself if you do not want it"
    if mark.path != str(target) and _edited(target, mark):
        return f"{target} is a copy that you changed, so it stays; delete it yourself if you do not want it"
    return ""


def _set_aside(target: Path) -> str:
    """Keep an edited SKILL.md under a name no harness loads, and say so."""
    skill = target / SKILL
    kept = target / f"SKILL.edited-{_sha(skill.read_bytes())[:8]}.md"
    os.replace(skill, kept)
    return f"you had changed {skill}, which is written from the record; your text is now in {kept.name} beside it"


def _remove(target: Path) -> bool:
    """Take the exported skill away, and its directory unless the user keeps a
    file there. The marker goes last: a crash before it, or a file of the
    user's, leaves a directory that is still known as an export."""
    skill = target / SKILL
    was_there = skill.is_symlink() or skill.exists()
    skill.unlink(missing_ok=True)
    ignore = target / IGNORE
    ours = {MARKER, *(f"{name}.tmp" for name in (MARKER, IGNORE, SKILL))}
    if ignore.is_file() and ignore.read_bytes() == IGNORE_TEXT.encode():
        ours.add(IGNORE)
    if {p.name for p in target.iterdir()} <= ours:
        for name in sorted(ours - {MARKER}):
            (target / name).unlink(missing_ok=True)
        (target / MARKER).unlink()
        target.rmdir()
        return True
    return was_there


def _why(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _wanted(world: World, labels: Labels, cfg: Config, result: ExportResult) -> dict[Path, tuple[RecordState, Placement]]:
    """The directories the log's exportable procedures belong in."""
    wanted: dict[Path, tuple[RecordState, Placement]] = {}
    for rec in sorted(views.exportable(world, labels, cfg), key=lambda r: r.id) if cfg.skills_export_files else ():
        name = skill_name(rec.id)
        if not NAME_PATTERN.fullmatch(name):
            result.skipped.append({"record_id": rec.id, "reason": f"skill name {name!r} is not a valid skill name"})
            continue
        targets, missing = placements(rec, cfg)
        for why in missing:
            result.skipped.append({"record_id": rec.id, "reason": why})
        for placement in targets:
            wanted[placement.root / name] = (rec, placement)
    return wanted


def _export(target: Path, rec: RecordState, text: str, placement: Placement, signed: tuple[str, str], result: ExportResult) -> None:
    skill = target / SKILL
    marker = Marker(rec.id, *signed, str(target), _sha(text.encode()))
    if target.is_symlink() or target.exists():
        old = None if target.is_symlink() else _marker(target)
        if old is None or old.record_id != rec.id:
            why = f"{target} exists and is not managed by rka-memory"
        else:
            why = _not_ours(target, old, marker.log, held=True)
        if why:
            result.skipped.append({"record_id": rec.id, "reason": why})
            return
        if _edited(target, old):
            result.skipped.append({"record_id": rec.id, "reason": _set_aside(target)})
        if skill.is_file() and skill.read_bytes() == text.encode():
            if old != marker:
                _write(target / MARKER, marker.text())
            result.unchanged.append(str(target))
            return
    target.mkdir(parents=True, exist_ok=True)
    # Marker first: a crash after it leaves a directory the next run still owns.
    _write(target / MARKER, marker.text())
    if placement.project is not None:
        # Inside someone's repository: keep the generated skill out of git.
        _write(target / IGNORE, IGNORE_TEXT)
    _write(skill, text)
    result.written.append(str(target))


def _remove_stale(world: World, cfg: Config, wanted: dict[Path, Any], log: str, result: ExportResult) -> None:
    """Remove this log's exports that no record asks for any more, among them
    those of a record that was taken out of the log by hand."""
    links = []
    for root in _roots(world, cfg):
        try:
            targets = sorted(root.iterdir()) if root.is_dir() else []
        except OSError as exc:
            result.skipped.append({"record_id": "", "reason": f"cannot read {root}: {_why(exc)}"})
            continue
        for target in targets:
            record_id = ""
            try:
                mark = None if target in wanted else _marker(target)
                if mark is None:
                    continue
                record_id = mark.record_id
                if target.is_symlink():
                    links.append((target, record_id))
                    continue
                if why := _not_ours(target, mark, log, held=record_id in world.records):
                    result.skipped.append({"record_id": record_id, "reason": why})
                    continue
                edited = _edited(target, mark)
                if edited:
                    result.skipped.append({"record_id": record_id, "reason": _set_aside(target)})
                if _remove(target) or edited:
                    result.removed.append(str(target))
            except OSError as exc:
                result.skipped.append({"record_id": record_id, "reason": f"cannot remove {target}: {_why(exc)}; delete it yourself"})
    in_use = {rec.id for rec, _ in wanted.values()}
    for link, record_id in links:
        if record_id not in in_use and (link / SKILL).exists():
            result.skipped.append({"record_id": record_id, "reason": f"{link} is a link to a copy of this skill, so it stays; delete it yourself if you do not want it"})


def export_skills(memory: Memory) -> ExportResult:
    """Reconcile SKILL.md files with the ledger. With `skills.export_files` off
    nothing is written and earlier exports are removed: a harness that gets
    skills through its plugin (dsh) should not find them as files, which any
    session can read whatever its packet arm. A directory that cannot be read
    or written is reported and the rest go on. One export runs at a time, so
    that none takes another's half-written skill for one the user edited."""
    cfg = memory.cfg
    result = ExportResult()
    with memory.ledger.exclusive("export"):
        world = memory.current()
        labels = memory.labels(world)
        signed = _sign(cfg)
        wanted = _wanted(world, labels, cfg, result)
        for target, (rec, placement) in wanted.items():
            try:
                _export(target, rec, render(rec, world, labels, cfg, placement), placement, signed, result)
            except OSError as exc:
                result.skipped.append({"record_id": rec.id, "reason": f"cannot write {target}: {_why(exc)}"})
        _remove_stale(world, cfg, wanted, signed[0], result)
    return result


def bring_up_to_date(memory: Memory, record_ids: Collection[str] = (), now: datetime | None = None, limit: float | None = None) -> list[str]:
    """An export that makes no new skill: what follows when records move, by a
    verdict or by the gate, so that neither a skill that is out of force nor a
    rule that is, inside another's skill, waits for the next mining to go.
    Returns what the user should hear about the skill files of `record_ids`:
    one that stays can still be loaded. `limit`: seconds to wait for another
    export to end."""
    result = ExportResult()
    with memory.ledger.exclusive("export", limit=limit):
        world, cfg = memory.current(), memory.cfg
        labels, signed = memory.labels(world, now), _sign(cfg)
        wanted = _wanted(world, labels, cfg, ExportResult())
        for target, (rec, placement) in wanted.items():
            try:
                if (target / SKILL).is_file():
                    _export(target, rec, render(rec, world, labels, cfg, placement), placement, signed, result)
            except OSError as exc:
                result.skipped.append({"record_id": rec.id, "reason": f"cannot write {target}: {_why(exc)}"})
        _remove_stale(world, cfg, wanted, signed[0], result)
    return [s["reason"] for s in result.skipped if s["record_id"] in record_ids]
