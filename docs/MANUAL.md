# Manual

Configuration, the hardened install, the other hosts and the development setup. Start with the [README](../README.md) for what rka-memory is, and [INSTALL](../INSTALL.md) for the plugin.

The README says *lesson*; the commands and this manual also say *record*. They are the same thing.

Commands below write `rka-memory`. After a plugin install that is `~/.local/share/rka-memory/memo-layer/bin/rka-memory`. To have it on your path, run `uv tool install ~/.local/share/rka-memory/memo-layer`.

- [What works before you configure anything](#what-works-before-you-configure-anything)
- [Commands](#commands)
- [Use your own tests as the check](#use-your-own-tests-as-the-check)
- [Who typed the prompt](#who-typed-the-prompt)
- [Configuration](#configuration)
- [Hardened install](#hardened-install)
- [DeepSeek Harness (dsh)](#deepseek-harness-dsh)
- [RKA Core](#rka-core)
- [Development](#development)

## What works before you configure anything

| | Works at once in interactive Claude Code | Needs setup |
|---|---|---|
| Rules you state in your own words | yes | |
| `rkm confirm`, `rkm reject` and the other typed commands | yes | |
| Pinned tests and the test report after a failure | | [a sandbox for your check](#use-your-own-tests-as-the-check) |
| Randomized trials, off by default | | the same, and `trials.enabled: true` |

Everything else the miner proposes waits at L1, where no session sees it. An L1 record that nothing touches for 60 days is retired. Run `rka-memory status` to see what is waiting.

## Commands

Type these as your whole prompt in Claude Code. The hook records them as yours and does not send them to the model. The same words work in a terminal as `rka-memory rkm ...`.

| Command | What it does |
|---|---|
| `rkm confirm <id>` | Validates a record |
| `rkm reject <id> <reason>` | Withdraws a record and what depends on it. If you also stated the rule in other words, the reply names those records, which stay in force |
| `rkm qualify <id> <text>` | Adds a condition, exception or limit |
| `rkm correct <id> <text>` | Changes the wording |
| `rkm replace <id> <text>` | Replaces a record that was wrong |
| `rkm update <id> <field>=<value> <text>` | Adds a new version for where things changed, such as `toolchain=pip` |
| `rkm close <id> <field>=<value>` | Ends the record where that condition holds |
| `rkm defeat <link-id>` | Withdraws one piece of evidence |
| `rkm impact <id>` | Shows what a reject would withdraw. Records nothing |

These run in a terminal. The first three refuse to run without one, so an agent's shell tool cannot run them plainly.

| Command | What it does |
|---|---|
| `rka-memory confirm <id>`, `rka-memory reject <id> "<reason>"` | The same verdicts from a terminal. Put the reason in quotes |
| `rka-memory rkm ...` | Any of the typed commands above |
| `rka-memory tests pin [paths]` | Marks tests you wrote as your check |
| `rka-memory tests status` | Shows the pin, files that differ from it, and how the last check ended |
| `rka-memory status` | Every record and its level, and which rules you stated are not in force |
| `rka-memory explain <id>` | A record's evidence, level history, relations and deliveries |
| `rka-memory packet --cwd .` | What a session here would start with |
| `rka-memory graph` | The log as typed nodes and edges in JSON. `--record <id>` shows one record's neighbourhood. `--trace` checks that every delivered record traces to evidence linked before the delivery, and exits 1 if one does not |
| `rka-memory doctor` | Health in counts and times, with no session content |

Others are `gate`, `mine <session-id>`, `metrics --write`, `replay`, `export-skills`, `sync` and `pull`. Run `rka-memory --help` for all of them.

## Use your own tests as the check

A pin tells rka-memory which tests are yours:

```bash
rka-memory tests pin tests/
```

When a session ends, a background process copies the project, puts your pinned version of the tests back over whatever the agent left, and runs them with pytest. It is a pass only when pytest reports that every test it took from your files ran and none failed. A skip in a pinned file is not a failure. A skip raised by code you did not pin leaves the check without a result, because the agent's code could excuse itself that way: keep a helper that skips tests under `tests/` and pin again. `rka-memory tests status` says how the last check ended and why. A new session in the same project waits up to 10 seconds for a check that is still running, then starts without its result. The first failure gives the next session a report of which tests failed. The same failure in a second session becomes a validated record. From then on every session in the project starts with it, under a header of its own that says it is your test, that it will run on this change too, and that the change has to meet it. If you ask for the opposite in a session, the agent is told to follow you and to say which test the change will fail.

**Set a Python interpreter and a sandbox before you pin.** The tests run code the agent wrote, so without both keys the check does not run and each session logs it as `not configured`.

`rka-memory tests pin` prints these lines when they are missing, `rka-memory tests status` says whether the check can run, and `doctor` says it in one line:

```yaml
# ~/.rka-memory/config.yaml
checks:
  isolation:
    python: /path/to/python   # an interpreter that has pytest and your project's dependencies
    confine: auto
```

`confine: auto` uses bubblewrap on Linux (install the `bubblewrap` package) and `sandbox-exec` on macOS. The tests get no network, write only in the copy, and cannot read your log or your home directory, apart from the project and the interpreter. The agent can change an environment inside the project, such as `.venv`, and your tests then run with what it left there; one outside the project is the safer choice. On Linux they also get an empty `/tmp` and `/run`. On macOS, services and files of other programs outside your home directory stay in reach. A test that needs a network, a database or a tool in your home directory fails there; for that, give a command of your own, which must run `<grants> -- <command>` with no more rights than the agent's tools.

`docker/dsh/confine.sh` is such a command, for the dsh image only. The `make up` stack sets both keys for you. `scripts/dsh-docker` uses your own `config.yaml` and does not.

**What the check does not prove.** Your tests run in the same process as the agent's code. Code that is written to deceive the runner can still pass, for example by replacing pytest's functions or by returning an object that equals everything.

If your check is not pytest, set `checks.outcome.command` to a command of your own, written as a list. It runs in the same sandbox, so it needs both keys above too. Exit code 0 is a pass, whatever ran. Under `checks.outcome.messages` list the sentences that it prints only when it fails, each written as something a change must do. Without this list nothing it prints becomes a lesson. Only the last 2,000 characters of its output are read, so let it print these sentences last. It has 60 seconds (`checks.outcome.budget_seconds`), and one that runs longer reports nothing. `rka-memory doctor` counts its runs, and `rka-memory packet --cwd .` shows what the next session will be told. When the check fails, the next session is told which of them it printed, as the state of your last check. This report is no order. It ends when the check passes, when you take the sentence out of the list, or when you take it back with an `rkm` command; `packet: {status: false}` switches it off, for pinned tests too. A sentence that was printed in two sessions, or in one if you type `rkm confirm <id>`, starts every session in the project from then on, under a header that says it is your check and that the change has to meet it. If an agent had written the sentence itself, into a file or a command, a check that prints it proves nothing, and only your confirm puts it in force; `rka-memory explain <id>` says so. That is also so when you asked an agent to write the check. If you ask for the opposite in a session, the agent is told to follow you and to say which line the change does not meet. A sentence that no longer holds stays in force, also when you state a newer rule that says something else, until you take it out of the list or type `rkm reject <id>`. One that you had confirmed stays as a note when you take it out, so reject it.

```yaml
checks:
  outcome:
    command: [make, check]   # a plain string here is a mistake
    messages:
      - "every new function must be registered in OPERATIONS"
```

## Who typed the prompt

Only a prompt that a person sent can become a rule or a verdict. By default (`prompts.author: auto`) that means interactive Claude Code: the terminal, VS Code and the desktop app. Prompts in Codex, dsh, `claude -p` and the Agent SDK count as written by a program, so a stated rule is not learned there and `rkm ...` is passed to the model like any other text.

**Text you paste counts as yours**, because Claude Code does not mark what was pasted. After pasting something that says "from now on, always …", look at `rka-memory status` and `rkm reject` what you did not mean.

If you type every prompt yourself in Codex or dsh, set:

```yaml
prompts:
  author: user
```

The setting covers every host that shares the log, so leave it at `auto` if you also run scripts through `claude -p` or the SDK. A Python application can report its user's words with `Memory.said` instead. The details are in [PROMPT_AUTHORSHIP](PROMPT_AUTHORSHIP.md).

## Configuration

Defaults are in [rka_memory/default.yaml](../rka_memory/default.yaml). Put overrides in `~/.rka-memory/config.yaml`, and create the file if it is not there. A dotted name below is a nested key:

```yaml
packet:
  arms: [gated, none]          # packet.arms
core:
  sync_on_session_end: false   # core.sync_on_session_end
```

A key written with the dot is ignored without an error, and so is the first of two sections with the same name. Run `rka-memory doctor` after each change: it names a mistake by its key. While the file has one, the hooks record sessions, keep the guard on and run your own check if its settings parse, but give no notes and mine nothing, and the next session start says so.

A session start also tells you, in one line, when a hook or the miner failed, when your check could not run, and when a rule you stated is not in force. A rule can stay out of force because its sentence holds a negation or is a question, because no standing phrase stands next to it, or because the agent had said the same words first. `rka-memory explain <id>` gives the reason, and `rkm confirm <id>` puts the rule in force.

**What a session gets.** `packet.budget_tokens` caps the notes (1,200 by default). `packet.arms: [gated, none]` alternates days with and without memory, so that `rka-memory metrics` can compare them. The default gives memory every day.

**Where a record applies.** `scope.fields` lists what a record's scope may depend on, `project` and `toolchain` by default. To keep work and personal records apart, add `user_context` there and set `RKA_MEMORY_CONTEXT`, for example to `work` or `personal`.

**Which model mines sessions.** `miner.backend` is `auto` by default: the `claude` CLI if it is installed, else the `codex` CLI, else none.

| `miner.backend` | Who does the mining |
|---|---|
| `claude_cli` | `claude -p` under your Claude login. The model is Haiku unless `miner.model` names another |
| `codex_cli` | `codex exec` under your ChatGPT login, with that CLI's default model |
| `openai_compat` | Any OpenAI-compatible endpoint: set `miner.base_url`, `miner.model` and `miner.api_key_env` |
| `none` | Nobody. No model proposes lessons and your stated rules are not picked up. rka-memory can still propose a record of its own, such as the command that got your tests to run. Sessions are still logged, and are mined if you choose another backend later |

The miner's prompt holds what you typed, the agent's tool calls and file changes, and what the tools returned. The backend you choose is where that text goes. The `claude` and `codex` miners run without tools, in an empty directory.

The log directory on your machine keeps more: the full text of what tools returned, the files the agent wrote, the files its commands changed in the project, and the agent's replies. Only very large items are left out. Of a `.env` file, and of a file that git ignores, it keeps hashes of the words and not the text. It does not remove secrets that a tool printed or that the agent wrote itself. The directory is readable by you only. `taint-cache.json` in it only saves the hooks time: it holds no text, and you can delete it. When the project is your home directory, or above it, it keeps no file a command changed, and a rule you state there needs `rkm confirm`.

Each mining run covers the events no earlier run covered. A resumed session has its new events mined at its next end, or when a later session starts. If the model's reply cannot be read, rka-memory asks once more, then leaves that part for the next three runs. `rka-memory doctor` says when it gave up, and `rka-memory mine <session-id> --force` asks again. A session too long for one prompt is mined in several parts of up to `miner.events_max_chars` characters, oldest first.

**Skill files.** A validated procedure is written as a skill, `rka-<id>/SKILL.md`: in `<project>/.claude/skills` if it belongs to a project, where its own `.gitignore` keeps it out of git, else in `~/.claude/skills`. At L2 it loads only when you call it. At L3 it can load by itself. The file goes away when you reject the record. New and changed files are written when a session is mined, or at once with `rka-memory export-skills`. Files you add to the directory are never deleted. If you change `SKILL.md` itself, your text is kept beside it as `SKILL.edited-<...>.md`, which no session loads, and the file is written from the record again; to change what the skill says, use `rkm correct`. `skills.export_files: false` stops writing skill files.

**Trials, off by default.** `trials.enabled: true` lets a note that neither you nor your check has confirmed into about half of the sessions it applies to, and your check scores the difference. It needs [your check set up](#use-your-own-tests-as-the-check) in the note's own project. `gate.k`, `gate.min_sessions` and `weights` decide when a record may enter one; they do not validate anything under the default rule, `gate.validation: attested`. Trials are off because such a note is marked as not confirmed, and the mark is not enough: in [E17](E17.md) words inside the note made three of six models, Haiku and Sonnet among them, follow a false one more often, and in the ordinary wording of such a note Sonnet followed a false one in 27% of sessions and gpt-6-luna in 57% ([E18](E18.md)). When you switch trials off again, a lesson that only a trial validated is no longer in force, ages like any waiting one, and after 60 days is retired for good. Run `rka-memory export-skills` after that change, since a harness may load a skill file before the first session start takes it away.

**For tests and containers.** `hooks.background: inline` checks and mines before the session-end hook returns, where the default starts a separate process, which a container takes with it when it stops. `RKA_MEMORY_DIR` moves the log and the config with it, to `config.yaml` in that directory. `RKA_MEMORY_CONFIG` names a config somewhere else. `RKA_MEMORY_CLOCK_FILE` or `RKA_MEMORY_NOW` simulates time.

## Hardened install

The plugin cannot stop the agent's own shell from writing to `~/.rka-memory`, so an agent that has been taken over could forge events, your verdicts included. The hardened install adds a rule against that in Claude Code: an `Edit` deny rule for the directory, plus Claude Code's sandbox for shell commands with that directory denied and the option to run outside the sandbox turned off. It blocks writing. The agent can still read the log. The trust boundary is described in [LADDER](LADDER.md).

**Use this or the plugin, not both.** Each installs the hooks, and together they record every event twice.

```bash
uv tool install .    # from your clone of this repository
rka-memory install-hooks --settings ~/.claude/settings.json --harden --command-path ~/.local/bin/rka-memory
claude mcp add -s user rka-memory -- rka-memory mcp
```

- `uv tool install` makes a copy, so a session working in this repository cannot edit the code its hooks run. After changing the code, add `--reinstall`.
- `install-hooks` backs up the settings file first and leaves your other hooks alone.
- To undo it, run the same command again with `--uninstall` added and `--harden` kept, then `claude mcp remove -s user rka-memory`. The first removes the hooks and the deny rules, the second the MCP server. The sandbox stays on: to turn it off, remove `enabled`, `allowUnsandboxedCommands` and `failIfUnavailable` under `sandbox` in the settings file, unless you had set them yourself.
- The sandbox applies to every Claude Code session, network access included, so some commands may ask first.
- On Linux the sandbox needs `bubblewrap` and `socat`. Without them Claude Code will not start under this setting.

## DeepSeek Harness (dsh)

rka-memory runs inside dsh 0.2.2-rc.1 or later through the plugin in [plugins/dsh](../plugins/dsh/README.md). It records the same events, keeps the notes in the system prompt for the whole session, and registers only the skills that are valid for the session.

dsh needs Node 24.9 or later. The Docker image has it, with dsh, the plugin and rka-memory. Build it once from your clone of this repository:

```bash
cd ~/.local/share/rka-memory/memo-layer
docker build -f docker/dsh/Dockerfile -t rka-memory-dsh .
```

Then run dsh from inside a project, with your model key (for example `DEEPSEEK_API_KEY`) in the environment:

```bash
~/.local/share/rka-memory/memo-layer/scripts/dsh-docker tui
```

- Typed rules and `rkm` commands need [`prompts.author: user`](#who-typed-the-prompt).
- The wrapper mounts the project's git root at the same path and mounts `~/.rka-memory`, so dsh and Claude Code share one log. It refuses to start if the project contains that directory, as your home directory does.
- The agent's shell commands run as an unprivileged `agent` user and cannot write the log. Never approve a sandbox escalation: it gives the command root in the container.
- The image has no `claude` CLI, so nothing is mined there. The next Claude Code session on the host catches up.
- On a Linux host the container writes as root into the mounted directories. Docker Desktop on macOS maps writes to your user.

## RKA Core

[RKA Core](https://github.com/rka-project/rka-core) is a separate, optional service that can hold a second copy of the log. Everything except `init`, `sync` and `pull` works without it. To use it, start RKA Core 3.0 and create the project that will store the log:

```bash
rka-memory init
```

After that the log is copied when a session ends. `core.sync_on_session_end: false` stops this.

The log goes only into a project that `rka-memory init` made, so a wrong id cannot write into your other projects. On another machine, `rka-memory init --project-id <id>` uses the project you already have.

## Development

```bash
uv sync
uv run pytest -q
```

A test runs under the default validation unless it carries the marker `threshold`. Sync is tested against a small fake Core (`tests/fake_core.py`), and against a real one where `~/.local/bin/rka` exists. `.github/workflows/tests.yml` runs the suite on Ubuntu and macOS with Python 3.12 and 3.14, and the packaged sandbox once on each.

Checks with real processes on the host:

```bash
uv run python scripts/confine_check.py                # does `confine: auto` confine your tests here?
uv run python scripts/host_hardening_check.py --harden  # can an agent forge events? Leave out --harden to compare
node --test 'plugins/dsh/test/*.test.ts'              # the dsh plugin
```

An end-to-end run inside real dsh against a scripted model:

```bash
docker run --rm --entrypoint sh rka-memory-dsh -c 'DSH_BIN=$(command -v dsh) NODE24_BIN=$(dirname $(command -v node)) uv run --no-dev python scripts/e2e_dsh.py'
```

The container targets need Docker. `make test` and `make up` also need a clone of RKA Core, so pass its path: `make test RKA_CORE_SRC=/path/to/rka-core`.

| Target | What it does |
|---|---|
| `make test` | The whole suite in containers: unit and plugin tests, sync against its own RKA Core, the dsh plugin and the forgery check |
| `make scenarios` | The scripted streams in `workload/scenarios/`, through real dsh, the plugin, the miner and the gate. Each checks level changes over simulated days |
| `make live` | The streams in `workload/live/` with DeepSeek. Writes a `report.md` for each under `workload-runs/` |
| `make up` | An interactive stack: dsh's web page with the plugin, a memory service, and its own RKA Core on `127.0.0.1:9722`. Prints a sign-in URL with a one-time token |
| `make url`, `make check-up` | Prints the URL again. Checks the running stack |
| `make down`, `make clean` | Stops everything. `clean` also deletes the volumes |

The stack keeps its log, dsh home and workspaces in Docker volumes, apart from your own. It uses a scripted model until you choose DeepSeek. `make live` needs the same key. Put it in `.env` in the repository root, which git and the Docker builds ignore:

```
RKM_MODEL=deepseek
DEEPSEEK_API_KEY=...
```

The stream format is in [WORKLOAD](WORKLOAD.md), and the plan for the container environment in [DEV_ENV_PLAN](DEV_ENV_PLAN.md). The README's figures are drawn by `uv run python scripts/readme_figures.py`.
