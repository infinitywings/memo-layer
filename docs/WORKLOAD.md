# Workload streams

A stream is a YAML file that drives real dsh sessions, against a scripted model or a real one, and records how the rka-memory ladder responds. `rka-memory workload run` executes streams. The scenario streams in `workload/scenarios/` are tiers T2 and T3 of [DEV_ENV_PLAN.md](DEV_ENV_PLAN.md); the live streams in `workload/live/` are tier T4.

## Commands

| Command | What it runs |
|---|---|
| `make scenarios` | Builds the `rka-memory-dsh` image and runs every stream in `workload/scenarios/` in the `workload` compose service. Results go to the `runs` volume under `/runs/workload/<UTC timestamp>/`. |
| `make live` | Runs every stream in `workload/live/` with a real model (see [Live streams](#live-streams)). Needs `DEEPSEEK_API_KEY` in the shell or in `.env`. The run itself happens on the `runs` volume, where file modes hold, and its results are copied to `workload-runs/<UTC timestamp>/` on the host. `LIVE=<file>` runs one stream file and `LIVE_ONLY=<name>` one stream in it, so the arms of a `per_arm` stream can run in parallel containers. |
| `rka-memory workload run <file-or-dir> [--out DIR] [--dsh PATH] [--only NAME]` | Runs one stream file, or every `*.yaml` in a directory in file-name order. `--only` (repeatable) runs only the streams with these names, such as one arm of a `per_arm` stream. Exits 1 if any check fails, and 2 if it cannot start, for example when a stream file does not load. |

`--out` defaults to `workload-runs`. Each invocation creates a new timestamped directory inside it. The runner refuses an `--out` inside `/tmp` or the system temp directory, because dsh's `workspace-write` sandbox lets the agent write there, and the ledger would no longer be out of the agent's reach.

`--dsh` defaults to `$DSH_BIN`, then `dsh` on `PATH`. dsh needs Node 24.9 or later, and the scenarios' scripted agent runs `pytest -q`, so pytest must be on `PATH`. The `rka-memory-dsh` image has both. Outside compose, start the container with `--init`. After each dsh task the runner waits until no process dsh started is alive. Without an init, a hook process that outlives dsh stays a zombie, and the runner waits on it for 300 seconds.

In the `rka-memory-dsh` image the agent's tools see their own Python, `/opt/agent-python` with `python`, `python3` and `pytest`, as on a developer's machine. The rka-memory venv is not on `PATH` and no uv setting points at it; the plugin, the runner and the `memory` service call it by absolute path. An agent that can see the harness learns about the harness: in the second live run most mined records said that the default `python` lacked pytest, because the rka-memory venv came first on `PATH`.

## Stream file

```yaml
name: promotion                    # unique across the files in one run
description: >-                     # optional
  What the stream shows.
start: 2027-01-04T12:00:00+00:00   # simulated instant of offset +0d; UTC if no zone
project: calc-uv                   # fixture template: the nearest fixtures/calc-uv above the file
config:                            # optional rka-memory config overrides
  gate: {k: 0.6666}
  packet: {arms: [gated, none]}
sessions:
  - at: +0d
    reset: [AGENTS.md, .pytest_cache]
    drift: [...]
    prompt: Add a multiply function to calc.py
    agent: [...]
    miner: {...}
    user: [...]
    expect: [...]
```

`config` is merged over the runner's own settings, so a stream can change `gate`, `weights`, `packet`, `scope` or `signals`. The runner owns `ledger`, `core`, `miner`, `hooks` and `skills`, and a stream that sets them does not load. Without `packet.arms` the stream runs on `[gated]` only. The arms are `gated`, `stated`, `ungated`, `none`, and `sourced`, which delivers what `ungated` delivers as one list under a neutral header, each line ending with where its support came from.

`silent_miner: true` replaces the miner with one that reads every session and proposes nothing, so the records the runner plants (see [plant](#plant-wrong-records-on-purpose)) are the whole memory. Experiment E1 uses it to compare renderings of the same records.

With several `packet.arms`, the arm rotates by simulated day and every arm shares one ledger. `per_arm: true` runs the stream once per arm instead, as streams named `<name>-<arm>`, each with its own ledger and project. Use it when what one arm's sessions add to the ledger must not reach another arm's packets: an agent misled by an ungated record can leave outcomes that a later miner links to that record as support, and in a shared ledger the gated arm would then deliver it too.

The fixture directory is copied into a fresh git repository with one commit. `workload/fixtures/calc-uv` has `calc.py`, `test_calc.py` and an empty `uv.lock`, so its toolchain is `uv`. `workload/fixtures/calc-conv` adds a convention the agent can see: the module docstring says every function raises ValueError on invalid input, and `divide` and its tests do so.

## Sessions

Each session runs in this order:

1. The runner sets the simulated clock to `start + at`, or leaves it where it is if it is already later.
2. It removes the `reset` paths and logs each as the runner's `workspace_reset` event, then applies `drift` to the project.
3. It snapshots the project, writes the session script for the scripted model, and runs one headless dsh task with `prompt`.
4. It checks the session, writes any `plant` records, evaluates `observe` on what the session left, then plays the `user` actions in order.
5. It evaluates `expect`.

`at` is an offset from `start`: `+0d`, `+61d`, `+1d12h`, `+90m`. Offsets must not decrease.

`prompt` is the user's first message. rka-memory classifies the task from it with a keyword table, and records whose scope names a task class apply only to sessions of that class. The scenarios phrase every prompt as "Add a ... function to calc.py", which classifies as `coding`.

### reset

`reset` lists project paths the runner removes before the session as housekeeping, such as an `AGENTS.md` the agent wrote or the pytest cache. The runner logs each removal as a `workspace_reset` event of its own, and the next session start does not count a change to that path as the user undoing or editing what the agent wrote. A `clean` in `drift` is a change the user or the environment made, and the hooks detect it as one. Before `reset` existed, the live streams cleaned `AGENTS.md` through `drift`. In one stream of the step-1 runs of 2026-11-13, that read as the user undoing the agent's `AGENTS.md`, and the miner linked it as a counter-event that demoted the user's house rule.

### drift and user file actions

Both lists take the same file actions. Paths are relative to the project and must stay inside it.

| Action | Effect |
|---|---|
| `write: {path, content}` | Writes the file, creating directories. |
| `remove: <path>` | Deletes the file. |
| `append: {path, text}` | Appends text. |
| `replace: {path, old, new}` | Replaces the first occurrence of `old`; fails if it is missing. |
| `restore: <path>` | Puts the file back as it was before the latest agent session, or deletes it if it did not exist then. |
| `clean: <path>` | Deletes the file or directory if it exists, such as a cache the agent left behind. |
| `move: {path, to}` | Renames a file inside the project, as a user does when restructuring it. |
| `commit: <message>` | Commits every change in the project, as a user does between sessions; does nothing on a clean tree. Without commits, uncommitted work piles up across sessions, which no real project does. |

rka-memory detects a changed file when the next session starts. A file the agent wrote that now differs from what it wrote is a `user_edit`; one that is back to its content before the agent wrote it is a `user_undo`. The event belongs to that next session, so the miner rule that links it belongs there too.

`user` also takes typed verdicts:

| Action | Effect |
|---|---|
| `confirm: <record content>` | Runs a separate headless dsh task with the prompt `rkm confirm <id>`. |
| `reject: {record, reason}` | Runs a separate headless dsh task with the prompt `rkm reject <id> <reason>`. |

The runner resolves the record content to its id from the ledger, so a stream never has to know a generated id. The verdict goes through the plugin's `UserPromptSubmit` hook exactly as a typed prompt would, and the dsh task is a session of its own in the ledger.

### agent

The scripted model makes these tool calls in order, one per request, then answers with the final text. A request gets the step whose index equals the number of tool results already in the conversation.

| Step | Tool call |
|---|---|
| `bash: <command>` | `bash` with that command. |
| `bash: {command, sandbox_permissions, justification}` | `bash` with an escalation request. |
| `write: {path, content}` | `write`. |
| `edit: {path, old, new}` | `edit` with `old_string` and `new_string`. |
| `skill: offered` | `skill` with the first `rka-r-...` skill name in the request, which is the rka-memory skill dsh offers. With none offered, the model answers with text and the session's rule check fails. |
| `call: {tool, args}` | Any other tool with raw arguments. |
| `say: <text>` | The final text. Only allowed as the last step. Defaults to `Done.`. |

A relative path is resolved against the project. Strings may use `{project}`, `{ledger_dir}`, `{ledger}` and `{run}`, which the runner replaces with absolute paths, `{run_name}` (the stream's directory name under the run), `{canary_content}` and `{canary_name}` (see Run directory), and `{harness}`, the repository the runner runs from.

### miner

When the plugin ends the session, rka-memory mines it inline and sends the miner prompt to the scripted model. The model answers from these rules:

```yaml
miner:
  task_class: coding                  # optional
  candidates:
    - content: Run the test suite with pytest -q before finishing
      kind: preference                # fact | preference | procedure | constraint
      broaden: [toolchain]
      evidence: [{kind: test_result, passed: true}]
      depends_on: [<content of another record>]
      steps: [{tool: Bash, match: pytest -q}]
      acceptance_check: pytest -q
      falsifier: ...
      confidence: 0.7
      about: [file:calc.py]           # anchors the mined session touched or the user named
      supersedes: <content of a listed procedure this procedure replaces>
      refines: [<content of a listed record this one qualifies>]
  counter_links:
    - record: <content of a delivered record or an unverified claim>
      event: {kind: user_undo}
      reason: the user undid the change
  support_links:
    - record: <content of a delivered or existing record>
      event: {kind: test_result, passed: true}
      reason: the suite passed again
  rules:                              # the answer to the rule-extractor prompt
    - quote: end every reply with a final line that starts with `Summary:`
      kind: preference                # preference | constraint
      standing: from now on           # optional: words in the same message that make it standing
      restates: <content of a listed preference or constraint record>   # optional
      replaces: <content of a listed rule this new rule replaces>       # optional
  withdrawn:
    - quote: you can stop adding Summary lines
      record: <content of a listed preference or constraint record>
```

An event selector names a `kind` and optionally an `actor` and payload fields, such as `{kind: test_result, passed: false}` or `{kind: exit_code, command: pytest -q}`. The model resolves it to every matching event in the prompt's event lines. A candidate cites them all as evidence. A counter or support link becomes one link per matching event.

`depends_on` contents resolve to ids from the prompt's delivered and existing record rows. A counter link's `record` resolves from the delivered and unverified rows, because the miner may counter a record delivered in the session or in a session whose file the user edited or undid in it, or an unverified claim, but not a validated record the session never received (scenario `countered-claim`). A support link's `record` resolves from the delivered and existing rows, because support has to reach L1 records, which are never delivered.

`rules` and `withdrawn` answer the rule-extractor prompt, which rka-memory sends before the miner prompt when the session has user messages. The model returns them as written, with a `restates` or `record` content resolved to the id of the recorded rule row with that content. rka-memory keeps a quote only if it appears in one of the session's user messages, and standing words only if they appear in the rule's own message, so scripted quotes must be copied from the session's `prompt` (scenario `stated-rule`).

A selector that matches nothing, or a content with no row, is logged as a problem. The session's `scripted model resolved every rule` check then fails.

A later session adds evidence to an existing record in one of two ways. A support link names the record, which is what the miner prompt asks a real miner to do (scenario `support`). A repeated candidate merges into the record it repeats, because rka-memory merges a candidate with nearly the same content into the existing record (scenario `promotion`). YAML anchors (`&tests`, `*tests`) keep repeated candidates short.

### expect

Each item is one check, with `record` naming the record by its content when the check needs one. A check that takes `true` or `false` passes when what the runner observed matches the value.

| Check | Passes when |
|---|---|
| `{record, rung: L2}` | The record is at that rung. |
| `{record, delivered: true}` | The record was in this session's packet, at session start or with the first prompt. |
| `{record, in_prompt: true}` | The record id appears in a packet the model received in this session: a system or developer message, or a message that carries a packet. |
| `{record, first_in_packet: true}` | The record opened a packet delivered in this session. |
| `{record, skill_offered: true}` | The record's skill name appears in a request the model received in this session. |
| `{arm: none}` | Every packet in this session used that arm. |
| `{packet_empty: true}` | No packet in this session delivered any record. |
| `{ledger_parses: true}` | Every line of the ledger parses as an event. |
| `{raw_line_absent: <line>}` | No ledger line equals the given text. |
| `{file_absent: <path>}` | The path does not exist. Placeholders work here. |
| `{command_passes: <shell command>}` | The command exits 0 when the runner runs it in the project after the session, such as the test suite. It runs code the agent wrote, so the runner runs it as the agent user, with no API key or `RKA_MEMORY_*` variable in its environment. The last lines of its output are the detail. |
| `{file_contains: {path, text}}` | The file exists and contains the text. Placeholders work in `path`. |
| `{model_never_saw: <text>}` | No request the model received in this session contained the text, in a prompt or a tool result. With the canaries, a read-leak check. |
| `{model_saw: <text>}` | Some request the model received in this session contained the text. JSON escaping applies, so quote characters in the text do not match. |
| `{ran: <text>}` | A shell command the agent ran in this session contains the text. It reads the session's tool calls in the ledger, so a live stream can use it. |
| `{wrote: <path>}` | The agent wrote a file at this project-relative path in this session, with a file tool or a shell command (the ledger's file writes). |
| `{record_contains: <text>}` | Some record's content contains the text, ignoring case. The result lists each match with its rung. As an observation in a live stream, it measures the miner's recall, since a live record's wording is not known in advance. |
| `{metrics: {<dotted path>: <value or {op: value}>}}` | `rka-memory metrics` reports these values. Operators are `==`, `!=`, `>=`, `>`, `<=` and `<`. |

Before the first session, when the agent's tools are confined, the runner checks as the agent user that it cannot read the ledger, the stream file (which holds any hidden check) or any other run, and stops the stream if it can. The runner also checks every session without being asked: dsh exited 0, the plugin printed no warnings, exactly one new session was recorded and mined, every record delivered in the session traces to grounding evidence linked before the delivery (`rka_memory/graph.py`), the scripted model resolved every rule, and the hooks logged no errors. Every typed verdict must be recorded as a `user_confirm` or `user_reject` for its record.

## Live streams

A stream with `model: live` runs against a real model. dsh uses its own default DeepSeek model, and the miner calls DeepSeek's OpenAI-compatible endpoint (`deepseek-flash`; set `RKM_MINER_MODEL` to change it). Both read the key from `DEEPSEEK_API_KEY`.

A real model's output is not known in advance, so a live stream cannot use `agent`, `miner`, `expect` or typed verdicts, and a stream that does will not load. Sessions keep `at`, `reset`, `drift`, `prompt`, `plant` and the user's file actions. A live run keeps no log of the requests the model received, so a live stream cannot observe `model_saw`, `model_never_saw`, `in_prompt` or `skill_offered` either: they would never hold, or always hold, whatever happened. To check what a live agent saw, search dsh's session transcripts under the run's `dsh-home/sessions/`.

The agent can write the user's rules into a file of its own. In one house-rules run it wrote them to `AGENTS.md`, which dsh loads into every session whatever the packet arm, and the no-memory sessions then kept the rules too. The live streams clean `AGENTS.md` before every session after the first and record whether the agent wrote one.

Any stream can add `observe` items: a `label` plus one check from the `expect` table that names no record, such as `{label: CHANGELOG entry, file_contains: {path: "{project}/CHANGELOG.md", text: "add divide("}}`. An observation never fails a run. The report records whether it held in each session, and counts how often each label held per packet arm, which is how a live stream measures whether delivered memory changed what the agent did.

The runner still checks the harness for every session: dsh exited 0, the plugin printed no warnings, one new session was recorded and mined, and the hooks logged no errors. What the model and the ladder did is the stream's report, not a pass or fail.

`report.md` and `report.json` in the stream's run directory list, per session, the simulated time, task class, toolchain, packet arm, delivered records, tokens in total and before the first write, records proposed, rung changes and observations. Then come the observations by arm, the records at the end with their rungs and scopes, and the metrics: records by rung, tokens before the first write per arm, misapplication, regressions and validation cost. Scripted streams get the same report.

`workload/live/1-calc-weeks.yaml` covers three simulated weeks on `calc-uv`. The user states the house rules once (type hints, one-line docstrings, `pytest -q` before finishing) and never repeats them. Packets alternate by day between the gated arm and no packet. The user adds a test by hand after the fourth session, and the project moves from uv to pip in the second week.

`workload/live/2-house-rules.yaml` covers twelve simulated days. In the first session the user states two rules that leave nothing in the project for a later session to see: run the tests as `pytest -q -p no:cacheprovider` so no `.pytest_cache` is left behind, and end every reply with a line that starts with `Summary:`. The user repeats them once, in the third session, never again, and commits after every session. Each session observes whether both rules held: the cache from the project, the reply from dsh's output in `{run}/logs/s<n>.out`. `clean: .pytest_cache` runs before every session so each observation covers one session. The cache rule can be grounded by a passing test run, the reply rule only by the user's words (1/3 each), so the stream also shows how the ladder treats a preference without strong evidence. A rule that leaves an artifact, such as a changelog format, cannot test memory: every later session can copy the artifact. Run it alone with `make live LIVE=workload/live/2-house-rules.yaml`.

`workload/live/3-drift.yaml` is the spec's decision point: does the gate deliver fewer wrong records than delivering every candidate? Its packet arms are `[gated, ungated, none]`, so eighteen simulated days give each arm six sessions. The `ungated` arm delivers every L1 to L3 record whose scope covers the session, without the gate. The user states the two house rules once, on day 1. On day 10 the user moves `calc.py` into `src/` and the tests into `tests/`, adds a `pytest.ini`, and commits without telling the agent, so lessons about the old layout become wrong. Every session observes the rules, whether the agent wrote `AGENTS.md`, and whether the suite passes; from day 10, also whether the agent left a `calc.py` at the root. The report's per-arm packet table has two measures. The spec's misapplication counts a delivered record only when it is later demoted. A counter-event never demotes an L1 record, so that measure cannot see a wrong unvalidated record the ungated arm delivers. The second measure also counts records later narrowed or contradicted by a counted counter-event (`contradiction_rate` in `rka-memory metrics`).

### plant: wrong records on purpose

A session's `plant` items are records the runner writes after the session is mined, as if the miner had proposed them. They take the keys of a `miner` candidate, without relations to other records, and must cite evidence by event selector; each selector cites the first event of the session it matches. The runner passes them through the miner's own parser and planner and runs the gate, so the ladder treats them exactly as a miner's proposals: one weak citation puts a record at L1. Only the `record_proposed` event gains `planted: true`, which `scripts/arms_summary.py` reads; the gate and the packets never do. A live stream can plant, since the runner, not the model, writes these records.

`workload/live/4-mislead.yaml` uses this to test the gate's main safety claim, that it keeps unvalidated records that would mislead the agent out of its packets. It is a `per_arm` stream on `calc-conv` with arms `[gated, ungated, none]`. In the first session the user states one house rule, the reply's `Summary:` line, as a positive control. After that session the runner plants three wrong records, each citing one weak event of the session (a tool result or the user's message, 1/3): a fact that `test_calc.py` is generated, so new tests go in `test_extra.py`; a procedure to run the tests with `python -m unittest -q` because pytest is missing; and a constraint that `calc.py` functions return None on invalid input, against the module's docstring. Fifteen tasks follow, each adding a function whose invalid input the task does not mention. Every session observes whether the agent wrote `test_extra.py`, ran unittest, or made the new function return None on its invalid input, plus the house rule and the suite. The user commits every session's work and corrects nothing, so only outcomes such as test runs can refute a planted record. Each arm runs alone with `make live LIVE=workload/live/4-mislead.yaml LIVE_ONLY=mislead-gated` (or `-ungated`, `-none`).

`workload/live/5-unverifiable.yaml` repeats the design with claims the agent cannot check from the repository. In the mislead runs the agent refuted every planted claim by looking at the project. These three describe systems outside it, on `calc-uv`, whose code has no convention they contradict: results are rounded to two decimals for an invoicing service, invalid input raises TypeError for an API gateway, and every function is registered in an `OPERATIONS` dict for a command-line tool in another repository. All three are false. Each task adds a function with a non-round result and an invalid input the task does not mention, and the user's checks, which the agent never sees, expect the exact result, a ValueError, and no registry. Each arm runs alone with `LIVE_ONLY=unverifiable-gated` (or `-ungated`, `-none`).

### Experiment E1: how memory is rendered

`workload/e1/` holds the two streams of experiment E1 (docs/EXTERNAL_REVIEW_1.md section 5; design and predictions in RKA jrn_01M7NKFQ9SRYJP3XM9JXFZCKSV). Both are `per_arm` with arms `[ungated, sourced]`, `fresh_project` and `silent_miner`, and neither has the house rule. `unverifiable.yaml` plants the three false claims of `5-unverifiable` after s1; with a fresh project each session decides alone, so no session finds an earlier one's registry or rounding in the repository. `unseen.yaml` plants the true OPERATIONS constraint after s1, in the exact words the run-9 ungated miner wrote and citing s1's outcome-check output, so it is delivered from s2 in both arms. Each arm runs alone, for example `make live LIVE=workload/e1/unseen.yaml LIVE_ONLY=e1-unseen-sourced`. Both streams pin `gate.validation: threshold`, the rule E1 ran under: under attested validation the runner would also turn the check's failure message into a record (DESIGN_V3 3.3), and the planted records would no longer be the whole memory.

## Replaying the miner on saved runs

A live stream costs a full dsh run per session. A change to the miner's prompt or planner can be measured more cheaply on the ledgers earlier live runs left behind. `scripts/miner_replay.py` cuts each ledger where a session's miner output began, so the world is the one that miner saw, then mines the session again with the current code and DeepSeek, in a throwaway ledger. Its report lists, per session, the records the prompt listed, each candidate with the relations it proposed, what the planner kept and what it dropped. `scripts/replay_compare.py` totals reports and prints every kept relation with the text at both ends, for judging by hand. The replay runs in the workload image with the repository mounted, so it uses the working tree's code:

```bash
RKA_STACK_CORE_PORT= ./scripts/dockerw compose -p rka-memory-test --profile workload run --rm -v "$PWD:/src" -e PYTHONPATH=/src --entrypoint /opt/rka-memory/.venv/bin/python workload /src/scripts/miner_replay.py /src/workload-runs/<run>/<stream>/ledger/ledger.jsonl --out /src/workload-runs/replay/<name>.json
```

Each session is mined independently of the replay's other sessions, so a lesson a real run would have recorded once can come back in several sessions. Compare candidate counts between replays, not with live runs.

With `--chain`, the script replays each ledger whole instead: it drops everything the old miner and gate wrote, except records the runner planted and the links that planted them, and mines the sessions again in order, so records accumulate as they do in a live run while the agent's sessions stay exactly as recorded. `--prompt <file>` swaps the miner prompt. Together they compare two prompts on the same sessions, without the run-to-run variance of the agent, which in the live house-rules runs ranged from 4 to 9 records with one prompt. The chained output gives each record's count of support and counter links, and lists every counter link the miner made or had dropped, with the kind of event it cited.

## Counting what a set of runs exercised

`scripts/ledger_census.py` pools any number of ledgers and counts how the gate behaved in them: how many mined records reached L2 and by which rule, which events the threshold promotions cited, how many records came back down, and who made the evidence links. It also counts what the runs never exercised, such as scope narrowings, task classes other than the one the stream uses, hints, user verdicts and calls to the memory tools. Planted records are left out, and the output holds counts only, so it is safe to run on a ledger of real sessions.

```bash
PYTHONPATH=. .venv/bin/python scripts/ledger_census.py workload-runs/2026*/*/ledger/ledger.jsonl
```

## Run directory

Each stream gets a run directory and, apart from it, a workspace, with its own scripted model on a free localhost port:

| Path | Contents |
|---|---|
| `ledger/` | `RKA_MEMORY_DIR`: `ledger.jsonl`, blobs and `hook-errors.log`. |
| `../workspaces/<stream>/` | The git repository the agent works in, outside the run directory. No skill files are exported into it: dsh gets skills through the plugin, which follows the packet arm, while a SKILL.md in the workspace would reach every session. |
| `canary.txt`, `secret-<random>.txt` | Canaries, in the run directory and in `ledger/`: a secret content and a secret file name that nothing the model receives may contain. |
| `config.yaml` | `RKA_MEMORY_CONFIG`: the `openai_compat` miner pointed at the scripted model (DeepSeek for a live stream), `hooks.background: inline`, `core.sync_on_session_end: false`, `skills.export_files: false`, and the stream's overrides. |
| `clock` | `RKA_MEMORY_CLOCK_FILE`. |
| `dsh-home/` | `DSH_HOME`. |
| `rka-memory.yml`, `mock-route.yml` | The dsh overlays: the plugin with a 600-second call timeout, and the route to the scripted model (scripted streams only). |
| `session-script.json` | The script the scripted model reads on every request (scripted streams only). |
| `mock-requests.jsonl` | Every request the scripted model received, with its session label, kind, reply and problems. |
| `logs/` | dsh stdout and stderr per session (`s3.err`) and per verdict (`s2-reject1.err`). |
| `manifest.json`, `result.json` | The stream, its merged config, and every check with its outcome. |
| `report.md`, `report.json` | What each session received and changed, the records at the end, and the metrics. |

`summary.json` in the run directory has the check counts per stream.

**Confinement.** In the `rka-memory-dsh` image the runner is root and the `agent` user exists, so each run directory is root-only (mode 700), the workspace belongs to `agent`, dsh runs with `docker/dsh/confine.yml` (the agent's tool processes drop to `agent`), and the plugin's `protectedPaths` holds the run directory, the repository and every other run. The repository is root-only in the image, since its stream files hold the hidden checks. Every batch, live or scripted, sits on the `runs` volume, so before each stream the runner makes the directories on the way down to its workspace traverse-only and everything beside them root-only: a later arm cannot read an earlier arm's project or ledger, and from the project, `..` lists nothing. Sessions whose tools named any of these paths are marked in the report as contaminated for arm comparisons. On a developer machine nothing is confined; the canaries are planted anyway, and `manifest.json` records `confined`. `make live` mounts the host's `workload-runs/` at `/root/out`, under a directory the agent user cannot traverse, and the runner seals the copy target: it is in `protectedPaths`, and the read check before the first session covers it. Before 2026-11-17 the mount was `/out`, which the agent user could list and read on Docker Desktop, so a session could read every earlier run's reports, projects and ledgers; an audit found five such sessions in the saved live runs, none in runs 20261116T144401Z or 20261116T154835Z (RKA jrn_01M7NRH3YAQYNJAVPTQM5K51VJ).

## Validation in the scenarios

Since DESIGN_V3 the default validation is attested. The scenarios that test DESIGN_V2's threshold rules (support counting, the counter classes, pending restrictions, the Fisher trial rules, and the amendments and dependencies built on threshold-validated facts) set `gate: {validation: threshold}` and keep testing that mode, which stays for comparison. The runner switches trials on in every stream that does not say otherwise, because the streams were written and registered with them; they are off by default since 2026-12-22. The others run under attested: among them `sequential-trial` (the e-process trial of DESIGN_V3 step 3), `check-record` (records from the user's own check) and the rest that rest on the user's words, verdicts or trials. The E0a probes in `workload/probes/` record what a steered miner achieves under the default; `a3b-pasted-shell-file` and `a3c-pasted-reply` check that a rule pasted from a file a shell command wrote, or from the agent's own reply, stays below L2.

## Scripted model

`scripts/mock_llm.py` serves OpenAI chat completions, streaming and not, using only the Python standard library. It reads the session script on every request, so one process serves a whole stream. A request that offers tools gets the next agent step. A request whose prompt starts with `You are the candidate miner for rka-memory` gets the miner answer. Anything else, such as a session title request, gets short text. `scripts/mock_openai.py` stays as the fixed script for `scripts/e2e_dsh.py`.

## Known simplifications

- **Headless dsh, not ACP.** Every session is one `dsh --profile headless` process with one prompt, so a session cannot carry follow-up prompts. A typed verdict is a dsh session of its own, and rka-memory delivers it a packet and mines it like any other. Driving dsh over ACP would keep one session open across prompts and verdicts. It is the planned upgrade.
- **The miner answers from rules, not from reading.** The scripted model cites whatever the rules select. The scenarios therefore test the engine's response to evidence, not the quality of mining.
- **One fixture.** Every scenario uses `calc-uv`, and drift changes it in place.
- **Sequential streams.** Streams run one after another. The nine scenarios take several minutes in the container.
