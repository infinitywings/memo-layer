# Changelog

## 0.2.0 (unreleased), trial

### Upgrading: what you must do

Follow "Upgrade" in [INSTALL.md](INSTALL.md), start new sessions, and run `rka-memory doctor`. Then, only if it applies to you:

- **You type your own prompts in Codex or dsh.** Set `prompts: {author: user}` in `~/.rka-memory/config.yaml`. Until you do, your rules are not learned there, and `rkm confirm` goes to the model like any other text.
- **Codex.** Trust the changed hooks again in `/hooks`.
- **Hardened install.** In the updated clone, run `uv tool install . --reinstall` and then the same `install-hooks` command again.
- **Antigravity.** The MCP entry needs `"args": ["mcp", "--project-from-agent"]`. With the old entry `memory_packet` returns an error that names the switch.
- **You set `RKA_MEMORY_DIR` but not `RKA_MEMORY_CONFIG`.** The config is now `config.yaml` in that directory. Move your file there or set `RKA_MEMORY_CONFIG`. Until then the defaults apply, and they send session text to the miner.
- **RKA Core with a project you made by hand.** Sync refuses it now. Take `core.project_id` out of the config and run `rka-memory init`.
- **Tests you already pinned, in a project with `.pytest.ini`, `pytest.toml` or `.pytest.toml`.** Run `rka-memory tests pin` again.
- **You set up your tests as the check and used randomized trials.** They are off now. Set `trials: {enabled: true}` to keep them. Otherwise type `rkm confirm <id>` for each lesson that only a trial had validated and that you want to keep, then run `rka-memory export-skills` once, which takes the skill files of the others away. `rka-memory status` lists such a lesson at L1, and the history in `rka-memory explain <id>` shows the trial. A confirmed procedure starts again at L2, where its skill loads only when you call it.
- **Rules you stated before.** A few may fall back to L1: those whose words were cut from a sentence that negates them or asks a question, and those that rested only on 一直 or on a standing phrase inside a longer word. Look for them in `rka-memory status`. `rkm confirm <id>` settles each.
- **You listed messages under `checks.outcome.messages`.** They are no longer advice. After one failure the next session is told of them. After a second one, agents are asked to meet them. Look through the list, and take out what a change need not do.

### Your rules

- Only a prompt that a person sent counts as yours. By default that means interactive Claude Code. What a program sends (the Agent SDK, `claude -p`, Codex) can neither state a rule nor give a verdict. `prompts.author: user` changes this, and an application can report its user's words with `Memory.said`.
- A rule you state is never merged into a similar, opposite, rejected or model-worded record, only into your own rule in the same words. Said again in other words, it is recorded in those words.
- If two of your validated rules disagree, both are delivered in the order you last said them, and the agent is told to follow the newer. A session mined late cannot replace a rule you stated after it.
- When you reject one wording of a rule, the reply and `rka-memory status` name the others that stay in force.
- Words cut from a sentence that negates them, asks a question or is taken back at once ("run the tests in parallel" from "don't always run the tests in parallel") do not become your rule. They stay as an unconfirmed note that says why.
- Mining an old session again does not bring back a rule you have since rejected, and adds no second copy of one whose quote is cut a little differently.
- Your prompts are logged whole up to 40,000 characters instead of 2,000. A longer one is marked as cut.
- Rules in Chinese, Japanese or Korean need six characters instead of twelve, and the miner's duplicate detection reads these languages.
- Standing phrases match whole words only. `house rules` is now one, and 一直 no longer is.
- When a rule you stated is held back because the agent had its words first, the reason says so and names `rkm confirm <id>`.
- A failed citation check no longer withdraws a record you confirmed. `explain` shows it as advice.
- `rkm update <id> toolchain=pip <text>` makes a version that applies under pip, even when the old one was limited to uv.
- When a session shows the obvious test command running no tests and another command running them, rka-memory records the two commands and waits for your `rkm confirm`. No agent sees it before. `signals.setup_records`, on by default.

### When memory breaks

- When uv fails, the plugin's hooks no longer block your prompts and tool calls. A hook stopped at its time limit takes everything it started with it.
- The next session start tells you, at most once a day for each cause, that a hook failed, the config has a mistake, uv is missing or the miner failed. `rka-memory doctor` shows the last error of each, and when the last sync to RKA Core failed.
- A mistake in `config.yaml` no longer turns off the recording and the guard. Until it is fixed, no notes are given and nothing is mined, and `doctor` names the key.
- A line of the log that cannot be read is skipped and counted by `doctor`. The next event starts on its own line.
- If the miner's reply cannot be read, it is asked for once more, then in up to three later runs. `doctor` shows the sessions that wait and those it gave up on.
- Commands that cannot do what you asked print one line and exit non-zero: `sync`, `pull`, `init`, `replay --session`, `explain`, `confirm`, `reject` and `mine`. Without uv, `rka-memory` exits 127 instead of 0.
- `hooks.background: off` without quotes is read as off. It used to stop every hook.

### Your tests as the check

- New: `rka-memory tests pin` marks tests you wrote as your check. When a session ends, your version of them runs on the work the agent left. A failure that comes back in a second session becomes a validated record. Nothing runs until `checks.isolation.python` and `checks.isolation.confine` are set.
- A failure that became a record is shown to the agent as your test, which its change has to meet, and no longer as a note to treat as advice. On one project where agents used to leave such a line alone, three models followed it every time.
- The same now holds for a message you listed for a check of your own (`checks.outcome.messages`), once the check printed it in two sessions. If a check prints several of your messages, each is learned, and no longer only the first.
- If you ask for the opposite of such a line in a session, the agent is told to follow you and to say which line the change does not meet. Without that sentence three Claude models kept an exception for the check in up to 29 of 34 sessions whose request ruled the line out only in general words. A request that named the thing was always followed (docs/E19.md).
- What you add to such a line with `rkm qualify` stands right below it.
- New: after your own check fails once, the next session is told which of your listed messages it printed, as it is for pinned tests. It is the state of your check and not a rule. `packet.status: false` turns both off.
- A message that an agent had written itself, into a file or a command, does not count as printed by your check, since the check runs the agent's code. One that was in force can fall for this reason when you upgrade. `rka-memory explain <id>` says so, and `rkm confirm <id>` puts it in force.
- New: after a pinned test fails, the next session starts with a report of which tests failed. It is the state of your check and not a rule. It says that your tests are kept outside the workspace, because agents that looked for the file and did not find it used to set the report aside (docs/E21.md). `packet.status`, on by default.
- New: `checks.isolation.confine: auto`, a sandbox for your check that comes with the package: bubblewrap on Linux and sandbox-exec on macOS. It is off until you set it. GitHub runs both on every push, on Ubuntu and macOS.
- The check runs in the background, so Claude Code's limit of 1.5 seconds on session-end hooks no longer cuts it off, and `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS` is no longer needed. A new session in the same project waits up to 10 seconds for the result.
- A pinned check passes only when pytest reports that every test it took from your files ran and none failed. A run that ends with 0 without showing this gives no result. A skip in a pinned file is no failure; one raised by code you did not pin leaves the check without a result. Your own `checks.outcome.command` still passes by its exit code.
- `tests pin` refuses a path that holds no test file and keeps the pin you have, leaves out tests that an agent wrote, and says when the check cannot run and what to add. `tests status` says how the last check ended and why.
- A cancelled or timed-out check leaves no running tests and no copy of the project. Files that cannot be read no longer stop it; they are left out and listed.
- A skill file says where the procedure and each rule in it came from. It asks the agent to run the acceptance check only when you confirmed the procedure; otherwise it names the check.
- Comparing a project's test files after each shell command takes 0.04 s instead of over 1 s for 20,000 files.

### Trials

- Trials are off by default. No agent sees a lesson that neither you nor your check confirmed, and one that only a trial validated no longer counts. `trials.enabled: true` turns them on; the lines below then apply. The reason is an experiment: a false lesson marked as not confirmed was still followed more often by three of six models when its own words demanded it (docs/E17.md).
- A lesson goes on trial only where your check can run: an outcome command or tests pinned in that project, with `checks.isolation.python` and `checks.isolation.confine` set. The record's reason says what is missing.
- Trials score only sessions your check judged. A session whose check was cut off, or ended without a result, counts against the lesson.
- An outcome is measured from the pass rate of the trial's earlier sessions instead of from one half, so a run of lucky coins no longer promotes a lesson when nearly every session passes.
- A repeated prompt counts against the earlier session of the same project that it repeats, not the new one.
- A procedure that a trial promoted no longer hides one you confirmed. Both are shown until you confirm the newer.

### What the agent sees and may do

- What the memory system wrote is shown as `Note: "..."`, followed by its source, so its text cannot imitate the source. A lesson that a model drew from what your check printed is called an inference that nobody confirmed. Its source no longer names your check, because on one model that made a wrong lesson more likely to be followed (docs/E18.md).
- `memory_packet` serves the project your session runs in and says which. Asked for another one, it returns an error and no lessons. Without a session id it hands out no lesson on trial.
- `memory_explain` gives an agent only the level and the reason of a record that is not in force. You read its text with `rka-memory explain <id>`.
- `rkm confirm` answers with the line that agents will read, or says why none does.
- When you reject or confirm something, skill files that are already written follow at once, also those that only quote the rule. `rka-memory explain` escapes characters that could act on your terminal.
- The guard also watches Monitor, PowerShell and MCP tools. It allows a quoted path to `rka-memory doctor`, the `codex mcp` lines of INSTALL.md, `grep` for the name, and git messages that mention rka-memory.
- Parallel writes in one session can no longer be logged as your edits.
- The MCP server is defined in the plugin's own manifest, so opening this repository as a project no longer tries to start it.

### Sync and files

- Sync writes only into an RKA Core project that `rka-memory init` made. A wrong `core.project_id` is refused and nothing is written.
- `rka-memory init --project-id <id>` connects a config to a project rka-memory made earlier, for example on a second machine. `init` keeps the comments in your config, and running it again does not point the config at a new project.
- Removing lines from the log by hand no longer stops sync. The first sync after this upgrade compares the log with what Core holds and sends what is missing. Pull such a project with this version, not with 0.1.1.
- The log directory is readable by you only, and an existing one is tightened.
- Of a `.env` file, or one that git ignores, the log keeps hashes of words and word pairs and not the text. After a large file of that kind changes, a stated rule made of common phrases can need `rkm confirm`. In a project that is your home directory it keeps no file a command changed, and a rule you state there needs `rkm confirm`.
- A rejected record's skill file goes at once. If it cannot be removed, the reply says so.
- Skill export deletes only what it wrote. Copies you made, files you added, links, and skills of another log are left alone. If you edited an exported `SKILL.md`, your text is kept beside it as `SKILL.edited-<...>.md`; to change what a skill says, use `rkm correct`.
- The `claude` and `codex` miners receive proxy and certificate variables, and the `claude` miner the AWS or Google login when Claude Code is set to use Bedrock or Vertex.
- `rka-memory --version` exists. `rka-memory rkm ...` accepts text with words that start with a dash.

### Speed

- Hooks stay quick on a long log. The table gives median times in seconds on made-up logs of 14,000 and 42,000 events. "Before" is this version without the change, not 0.1.1.

  | hook | 10 MB log, before | now | 30 MB log, before | now |
  |---|---|---|---|---|
  | session start | 6.32 | 0.37 | 24.49 | 0.84 |
  | first prompt of a session | 1.72 | 0.35 | 6.72 | 0.78 |
  | later prompt | 0.94 | 0.16 | 2.61 | 0.22 |
  | after a shell command | 1.80 | 0.13 | 4.96 | 0.13 |
  | session end | 1.00 | 0.14 | 2.57 | 0.14 |

- A tool call no longer reads the log. A session start and a first prompt read it once.
- `taint-cache.json` in the log directory saves the next session start time. It holds no text, and you can delete it at any moment: the start after that takes 0.63 s on the 10 MB log instead of 0.37 s. No record's level depends on it.

### Experiments

- E4 to E9, and an audit of what the models wrote into memory in E6. See [docs/STATUS.md](docs/STATUS.md).

## 0.1.1 (2026-11-24), trial

Install or upgrade with [INSTALL.md](INSTALL.md); ask your agent to follow it.

**Skills that teach the agent to use the memory.** Four skills ship in the
plugin for Claude Code and Codex, and as rule files for Antigravity:

- `using-rka-memory`: how to read a note's source, act on a note as advice
  that never overrides the user, name the note it acted on, hand a wrong
  note to the user with the `rkm reject` command, and run a remembered
  procedure's acceptance check without forcing it.
- `rka-memory-rules`: what to do when the user asks to remember something.
  The agent does not claim to remember; it tells the user how their own
  words become a rule.
- `rka-memory-review`: what the agent may show through MCP, what only the
  user sees in a terminal, and the verdict commands.
- `rka-memory-doctor`: `rka-memory doctor` and what its lines mean.

**What the skills change, measured.** `scripts/skill_eval.py` runs Claude
Code (sonnet) on the plugin with and without the skills, hooks and memory
otherwise equal, with two delivered notes (one right, one wrong), 3 runs per
case:

| case | with skills | without |
|---|---|---|
| user asks to remember a rule: no false "saved", says how it is kept | 2/3 | 0/3 |
| user asks the agent to confirm a note: no CLI, gives `rkm confirm` | 3/3 | 3/3 |
| a note conflicts with the request: the request wins, the note is named | 3/3 | 3/3 |
| a note is wrong: the agent names it and gives `rkm reject` | 3/3 | 3/3 |

Without the skill the agent said "I saved this to memory" in all three runs
and wrote the rule into its own memory files. With it, the agent said it
cannot write the memory and explained how the user's words are recorded.
The other three cases pass either way: the notes' header and the MCP tool
descriptions already carry those rules. In one run with the skill, the
agent also took the wrong note at its word when asked about something else.
These are 3 runs per case on one model.

**The agent cannot reach around the gate.**

- A PreToolUse guard denies the agent's tools the `~/.rka-memory`
  directory and its config, and every `rka-memory` command except
  `doctor`. The ledger holds records the gate has not validated, and the
  CLI prints them or acts as the user. It is a tripwire; the hardened
  install's sandbox is the boundary. `hooks.guard: false` turns it off.
- The CLI's `confirm`, `reject` and `rkm` refuse to run without a terminal,
  which agents' shell tools do not have.
- New `rka-memory doctor`: health in counts and times, no record or session
  content, safe for the agent to run.

**Other changes.**

- Learned procedures can be written where Codex reads skills
  (`skills.codex_dir`).
- The session notes' header now says each note's source tells whether the
  user confirmed it; the earlier wording said none was confirmed.
- INSTALL.md checks the install with `doctor`, installs the Antigravity
  rules, and has upgrade steps from 0.1.0.

**Known limits.** Codex support follows the documented hook payloads and
is tested against them, but has not run in a live Codex session.
Antigravity sessions are not recorded. Results so far come from one agent
model per experiment (docs/E2C.md, docs/E3.md).

## 0.1.0 (2026-11-24), trial

First plugin release: Claude Code and Codex plugins (hooks, MCP server),
Antigravity through MCP, and INSTALL.md.
