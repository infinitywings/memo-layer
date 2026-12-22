"""Reconcile skill directories with the procedure records at L2 and L3.

Claude Code loads a skill by its description and knows nothing about scope,
so where a skill is written is how its scope is enforced. A skill pinned to
projects goes into each `<project>/.claude/skills`, which Claude Code loads
only in that project; a skill with no project constraint goes into the
global `skills.dir`. A skill auto-loads only at L3 and only when every other
scope field is enforced as well; otherwise it stays user-invocable and the
scope-checked session packet carries it when it applies.

Each exported directory carries a marker file that names its record. Only a
real directory named after the record in its marker is ever rewritten, and
only when this log holds that record is it removed, so neither a user's own
skills, a copy of an exported one, nor another log's exports are touched. What
goes is the files written here; a file the user added stays, with its directory.
Running the export twice changes nothing the second time.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rka_memory.config import Config
from rka_memory.domain import RecordKind, Rung
from rka_memory.kernel import views
from rka_memory.kernel.labels import Labels
from rka_memory.skills.gate import skill_name
from rka_memory.world import RecordState, World

if TYPE_CHECKING:
    from rka_memory.service import Memory

MARKER = ".rka-memory"
SKILL = "SKILL.md"
IGNORE = ".gitignore"
IGNORE_TEXT = "*\n"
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


def _owner(target: Path) -> str | None:
    """The record whose export this directory is, or None when it is not one:
    a link, a directory without a marker, or a copy under another name."""
    marker = target / MARKER
    if target.is_symlink() or not target.is_dir() or not marker.is_file():
        return None
    record_id = marker.read_bytes()[:200].decode("utf-8", "replace").strip()
    return record_id if skill_name(record_id) == target.name else None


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


def _export(target: Path, rec: RecordState, text: str, placement: Placement, result: ExportResult) -> None:
    marker = target / MARKER
    skill = target / SKILL
    if target.exists() and _owner(target) != rec.id:
        result.skipped.append({"record_id": rec.id, "reason": f"{target} exists and is not managed by rka-memory"})
        return
    if skill.is_file() and skill.read_bytes() == text.encode():
        result.unchanged.append(str(target))
        return
    target.mkdir(parents=True, exist_ok=True)
    # Marker first: a crash after it leaves a directory the next run still owns.
    _write(marker, f"{rec.id}\n")
    if placement.project is not None:
        # Inside someone's repository: keep the generated skill out of git.
        _write(target / IGNORE, IGNORE_TEXT)
    _write(skill, text)
    result.written.append(str(target))


def _remove_stale(world: World, cfg: Config, wanted: dict[Path, Any], result: ExportResult) -> None:
    """Remove this log's exports that no record asks for any more. A record
    this log does not hold belongs to another log that shares the directory."""
    for root in _roots(world, cfg):
        try:
            targets = sorted(root.iterdir()) if root.is_dir() else []
        except OSError as exc:
            result.skipped.append({"record_id": "", "reason": f"cannot read {root}: {_why(exc)}"})
            continue
        for target in targets:
            record_id = ""
            try:
                record_id = "" if target in wanted else _owner(target) or ""
                if not record_id:
                    continue
                if record_id not in world.records:
                    why = f"{target} was exported by another log; delete it yourself if that log is gone"
                    result.skipped.append({"record_id": record_id, "reason": why})
                elif _remove(target):
                    result.removed.append(str(target))
            except OSError as exc:
                result.skipped.append({"record_id": record_id, "reason": f"cannot remove {target}: {_why(exc)}"})


def export_skills(memory: Memory) -> ExportResult:
    """Reconcile SKILL.md files with the ledger. With `skills.export_files` off
    nothing is written and earlier exports are removed: a harness that gets
    skills through its plugin (dsh) should not find them as files, which any
    session can read whatever its packet arm. A directory that cannot be read
    or written is reported and the rest go on."""
    cfg = memory.cfg
    world = memory.world()
    labels = memory.labels(world)
    result = ExportResult()
    wanted = _wanted(world, labels, cfg, result)
    for target, (rec, placement) in wanted.items():
        try:
            _export(target, rec, render(rec, world, labels, cfg, placement), placement, result)
        except OSError as exc:
            result.skipped.append({"record_id": rec.id, "reason": f"cannot write {target}: {_why(exc)}"})
    _remove_stale(world, cfg, wanted, result)
    return result


def remove_withdrawn(memory: Memory) -> ExportResult:
    """Only the removals of an export: what a verdict runs, so that a skill the
    user withdrew does not wait for the next mining to go."""
    world = memory.world()
    result = ExportResult()
    _remove_stale(world, memory.cfg, _wanted(world, memory.labels(world), memory.cfg, result), result)
    return result
