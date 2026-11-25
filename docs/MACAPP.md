# rka-memory as a Mac app

Status: design (2026-11-25). Nothing here is built. The open decisions are at the end.

The app builds on `release/0.1`: the plugin layout, `doctor`, the guard and the skills exist only there, not on `main`.

The app does three jobs. It carries its own copy of the engine, so a user needs neither uv nor Python. It registers the plugin with Claude Code, Codex and Antigravity, and repairs or removes it. It shows the user what the memory holds and why. The memory does not run in the app. Hooks and the MCP server call the engine directly, so the memory keeps working when the app is closed, and the user never has to open it during a session.

## What changes and what stays

Stays:

- The ledger, `~/.rka-memory/ledger.jsonl`, append-only JSONL. No database (decided 2026-11-25; a SQLite index can come later as a rebuildable cache inside `~/.rka-memory/`).
- The plugin's shape: manifests, hook files, skills, Antigravity rules. The plugin stays a thin shell around one launcher, `bin/rka-memory`.
- The guard, the gate, the verdict commands, the git install in INSTALL.md.

Changes:

- The launcher looks for the app's engine before it looks for uv.
- The engine gains one read-only subcommand for the inspector, `inspect --serve`.
- A `macos/` directory holds the app and the script that builds its engine.

## Files on disk

```
/Applications/RKA Memory.app/Contents/
  MacOS/RKA Memory                      the SwiftUI app
  Resources/engine/                     standalone Python 3.12 + rka_memory and its locked dependencies
  Resources/engine/bin/rka-memory       the engine's entry point
  Resources/plugin/                     the marketplace: manifests, hooks, skills, rules, launcher

~/.local/share/rka-memory/
  bin/rka-memory -> /Applications/RKA Memory.app/Contents/Resources/engine/bin/rka-memory
  marketplace/                          copied from Resources/plugin, one per app version

~/.rka-memory/                          ledger and config, unchanged
```

The stable link in `~/.local/share/rka-memory/bin/` is what every agent calls. The app rewrites it at launch, so moving or updating the app does not break hooks. The marketplace is copied out of the bundle because Claude Code and Codex record the marketplace's path and read it again on update. A path inside an app bundle changes when the app moves.

## The engine

The build script installs a python-build-standalone 3.12 interpreter into `Resources/engine`, then installs `rka_memory` and the versions pinned in `uv.lock` into it. The engine needs no network and builds nothing on first run, which removes the slowest and most fragile step of INSTALL.md (uv building an environment on the first hook call).

Speed is not the reason for the bundle. On this Mac the uv launcher starts `rka-memory --version` in about 70 ms and the interpreter called directly in about 50 ms (3 runs each, warm cache). Hooks run on every tool call, so the 20 ms is welcome but small.

The first build targets arm64 only. A universal build doubles the engine's size.

## The launcher

`bin/rka-memory` in the plugin tries, in order:

1. `~/.local/share/rka-memory/bin/rka-memory`, if the link resolves to a file that runs.
2. uv, as today.
3. Nothing: print one line to stderr and exit 0. A hook never blocks the agent.

One plugin layout serves both the git install and the app install. If the user deletes the app, hooks fall back to uv, and to a silent no-op without it. `doctor` gains a line saying which engine ran and whether its version matches the plugin's manifest, since a git-installed plugin can meet an app engine of another version.

## Registering the plugin

The app has an Agents screen with one row per agent: detected or not, installed version, state, and buttons for Install, Repair, Update and Uninstall. Every button runs the same steps INSTALL.md gives an agent, with the same rules:

- Back up any config file before merging into it (`<file>.bak-rka-memory`). Never overwrite one.
- Never edit permission or sandbox settings, never edit another tool's hooks, never read credentials.
- Never approve a hook-trust prompt. Where an agent requires one, the app says what the user must do and waits.
- Before running anything, show the exact commands; after, show their output in a log the user can copy.

A Mac app launched from Finder does not inherit the shell's PATH, so `claude` and `codex` are not found by name. The app resolves them once through the user's login shell (`$SHELL -lc 'command -v claude'`) and shows the absolute path it will use. The user can override it.

| Agent | Detect | Install | Verify |
|---|---|---|---|
| Claude Code | `claude --version` | `claude plugin marketplace add <marketplace>`, `claude plugin install rka-memory@memo-layer` | `claude plugin list --json` lists it enabled |
| Codex | `codex --version` | `codex plugin marketplace add <marketplace>`, `codex plugin add rka-memory@memo-layer`, `codex mcp add rka-memory -- <stable link> mcp`, `skills.codex_dir` in `~/.rka-memory/config.yaml` | `codex plugin list`, `codex mcp list`; then the user trusts the hooks in `/hooks` |
| Antigravity | `~/.gemini/config/` exists | merge `rka-memory` into `mcp_config.json` with the stable link as its command; copy the rule files after a conflict check | the JSON parses and lists the server; the user restarts it in Antigravity |

Two things improve on the git install:

- Codex's and Antigravity's MCP entries point at the stable link, not at a path inside a plugin cache. A plugin update no longer requires removing and re-adding the MCP server.
- Before installing for Claude Code, the app checks `~/.claude/settings.json` for old `rka-memory hook` entries, which would record every event twice, and offers to remove them with `install-hooks --uninstall`.

Codex's `plugin list` has no JSON output, so the app parses text there and must fail loudly, not silently, when the format changes.

**Updating.** When the app's version differs from the installed plugin's, the Agents screen shows "Update integrations". It copies the new marketplace, runs `claude plugin marketplace update memo-layer` and `claude plugin update rka-memory@memo-layer`, and the Codex equivalents. It then tells the user to start new sessions and, in Codex, to trust the changed hooks again. App updates themselves come later (see Distribution).

**Uninstalling.** Per agent, the steps in INSTALL.md. The ledger stays. Deleting it is a separate button with a confirmation that says it cannot be undone and that the ledger is everything rka-memory has learned.

## The inspector

### Data path

The app starts `rka-memory inspect --serve` from the engine and talks to it with one JSON object per line on stdin and stdout. There is no socket and no port, so no other process on the machine can query it. The serve mode only reads: it projects the ledger, computes labels in memory (`Memory.labels`, never `Memory.gate`, which appends), and projects again when the ledger's size or modification time changes. Labels come from the Python kernel only. The app never recomputes a rung, so the gate exists once.

Requests, each answered from structures that already exist:

| Request | Source |
|---|---|
| `overview` | `doctor.report`, which returns text lines today and needs a structured form |
| `records` (filters: rung, kind, project, text) | `Memory.labels`, `RecordState` |
| `record <id>` | `Memory.explain`, `Graph.around(id, depth)` |
| `impact <id>` | `Memory.impact` |
| `sessions` | session start and end events |
| `session <id>` | `graph.traces(session_id=...)`, the session's `packet_delivered` |
| `config` | the effective config |

### Screens

- **Overview.** The `doctor` numbers, each agent's integration state, the last session, whether mining is on and which backend runs it.
- **Records.** A table by rung (L0 to L3) with kind, scope, last rung change, and how many sessions received it.
- **Record.** The text and scope. A rung timeline. Every piece of evidence with its polarity, its actor, and whether the gate counted it, with the reason when it did not (written by the agent, taint, out of scope). The sessions that received it. Its `depends_on` and `supersedes` neighbors. The impact of rejecting it.
- **Sessions.** Per session, the notes delivered at its start, a condensed event timeline, and the records mined from it. This answers "why did the agent see this note".
- **Health.** Hook error counts by type and the miner's last runs. The app opens `hook-errors.log` in Console for the user and does not parse its content into the UI.

A graph view of the record neighborhood can come after these screens prove useful.

## The security boundary

The inspector shows records the gate has not validated and the text of sessions. The agent must not reach either.

- The app opens no port, registers no URL scheme that returns data, and writes no export the agent could read outside `~/.rka-memory/`.
- `inspect` is an `rka-memory` subcommand, so the guard already denies it to the agent's tools. This stays a tripwire. The boundary is still the hardened install's sandbox.
- Version 1 writes nothing to the ledger. The integrations screen writes agent configs and `~/.rka-memory/config.yaml`, which the user asked for by clicking.

If the inspector later gets confirm and reject buttons, an agent with computer use could click them, as it could type in a terminal today. A Touch ID prompt per verdict (LocalAuthentication) closes that: an agent cannot pass it.

## Distribution

- A DMG attached to the GitHub release, next to the git install.
- Signing with a Developer ID and notarization need an Apple Developer account. Every Mach-O file in the engine (the interpreter, each `.so` and `.dylib`) must be signed with the hardened runtime, or notarization fails. Without an account, builds are unsigned and the user opens them past Gatekeeper with right-click Open.
- Automatic app updates (Sparkle) come after the first signed release.

## Phases

Each phase ends in a check that runs without touching the host's `~/.claude`, `~/.codex`, `~/.gemini` or `~/.rka-memory`: tests set `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `HOME` and `RKA_MEMORY_DIR` to temporary directories, as the 0.1.1 upgrade check did.

1. **Engine and launcher.** The build script, the launcher's lookup order, `inspect --serve` with tests in Python. Check: in an isolated Claude Code config with no uv on PATH, a session records events through the bundled engine.
2. **App shell and Claude Code integration.** Detect, install, verify, update, uninstall. Check: the same isolated config ends with the plugin enabled, and uninstall leaves it as it was.
3. **Codex and Antigravity integrations.** Check: isolated `CODEX_HOME` and `HOME`; configs merged with backups; nothing else in them changed.
4. **Inspector, read-only.** Check: on a copy of a real ledger, every record in `rka-memory status` appears with the same rung, and the delivered notes per session match `packet_delivered`.
5. **Signed DMG.** Needs decision 2.
6. **Verdicts in the app.** Only if decision 1 says so.

## Open decisions

1. Does the inspector stay read-only, or does it get confirm and reject buttons (behind Touch ID)?
2. Is there an Apple Developer account for signing and notarization, or do trial builds ship unsigned?
3. Is a Mac-only app acceptable, with Linux users on the git install?
4. The app's name. This document uses "RKA Memory".
