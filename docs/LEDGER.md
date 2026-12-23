# Ledger event schema

The ledger is an append-only list of events. Everything else (sessions, records, rungs, scopes, deliveries) is a projection of it (`rka_memory/world.py`). Replaying the ledger reproduces every rung.

    event {id, session_id, ts, kind, actor, payload, state_hash}

- `id`: `ev_` plus 13 hex digits of milliseconds plus 8 random hex digits. Events that the adapter may detect more than once use a derived id (`domain.derived_id`), so a second detection appends a duplicate that the projection ignores.
- `ts`: ISO 8601, UTC.
- `actor`: set by the adapter, never by the model. `domain.KIND_ACTORS` lists the actors each kind allows; constructing any other pair raises. There are six: `user`, what a person typed or did; `app`, a prompt that a program composed (the Agent SDK, `claude -p`, Codex unless `prompts.author: user`), which is the turn's input but never the user's words ([PROMPT_AUTHORSHIP.md](PROMPT_AUTHORSHIP.md)); `model`, the agent or the miner; `tool`, what a tool of the agent's did; `env`, what the user's check printed; `runner`, rka-memory's own code.
- `state_hash`: hash of the session `State` when the event was written (empty for engine events).

The local spool is `~/.rka-memory/ledger.jsonl`. `rka-memory sync` copies it into an RKA Core project as journal entries (`type=log`, tags `rka-memory`, `rkm-kind:<kind>`, `rkm-session:<sid>` and `rkm-seq:<n>`, which counts up in ledger order, `request_id` = event id, so re-sending is idempotent). It goes on after the last event it sent, found by id, so lines removed by hand do not stop it. When that event is gone it reads what Core holds and sends the rest; an event that belongs before one Core already holds gets a fraction as its number (`rkm-seq:19/2`). It refuses a project that `rka-memory init` did not make. Core orders notes by a one-second `created_at`, so `rka-memory pull` restores ledger order from `rkm-seq`.

The Docker setup for dsh (`docker/dsh`, `scripts/dsh-docker`) mounts the same spool into the container. File locks may not cross the Docker VM, so if the host and the container append at the same moment one line can tear; the reader skips a line that does not parse instead of failing.

`taint-cache.json` beside the log holds answers and no words: for each rule the user stated, by a hash, whether the agent had written it before (DESIGN_V3 3.2). To work that out everything the agent wrote has to be read, which takes longer than a hook may. The answers are taken only while the log still begins with the bytes they were worked out from, the content store files those bytes name are unchanged, no session has got its start since, and the code is the same (`rka_memory/ledger/recall.py`). Nothing depends on the file but time, and it can be deleted at any moment.

## Kinds and payloads

| kind | actor | payload | grounding polarity |
|---|---|---|---|
| session_start | runner | `state` (State JSON), `source`, `cwd`, `transcript_path`, `model`, `harness` (`claude_code` or `dsh`), `parent_session` (set for dsh subagents) | none |
| user_msg | user, app | `text` (whole up to 40,000 characters; one an application composed, up to `signals.payload_max_chars`), `sha`, `prompt_id`, and `cut_from`, the length of a longer prompt | support or counter |
| user_said | user | `text`, `sha`, `cut_from`, as in `user_msg`: words an application vouches its user wrote, given outside the prompt (`Memory.said`) | support or counter |
| tool_call | model | `tool`, `input` (one-line summary: Bash command, file path, skill name), `tool_use_id` | none |
| tool_result | tool, env | `tool`, `tool_use_id`, `ok`, `summary` (truncated). From env: what the user's outcome check printed, `tool` = `outcome check`, `exit_code`, `output` (its tail) | support or counter |
| file_write | tool | `path`, `pre_hash` (`absent` if new), `post_hash`, `tool`, `tool_use_id` | none |
| file_snapshot | tool | a file a shell command left changed, kept so that taint can read it: `tool`, `tool_use_id`, `path`, `hash` of the kept content, or `marks` (hashes of its words) for a `.env` or git-ignored file, or `unstored` when neither was kept. With no `path`: the command changed more than the scan keeps, and `tests` names the test files among it | none |
| assistant_msg | model | `text`, what the agent said to the user, kept so that taint can read it; a clipped one has `full_hash` | none |
| exit_code | tool, runner | `code`, `command`, `tool_use_id`; `tests_seen`, how many tests the command's closing summary says ran, when it has one | support if code 0, else counter |
| test_result | tool, runner | `passed`, `command`, `tool_use_id` | support if passed, else counter |
| user_edit | user | `path`, `write_event_id`, `write_session_id`, `lines_added`, `lines_removed` | support or counter |
| user_undo | user | `path`, `write_event_id`, `write_session_id` | counter |
| user_repeat | user | `prompt_event_id`, `matched_event_id` (in an earlier session of the same project, whose trial outcome it makes bad), `similarity` | support |
| user_confirm | user | `record_id` | support, always inside scope |
| user_reject | user | `record_id`, `reason` | counter, always inside scope |
| user_amend | user | what an `rkm` command other than confirm or reject changed: `op` (qualify, correct, replace, update, close or defeat), `target`, and as the op needs them `text`, `condition` (one state field and its value), `link` (the evidence link defeated) and `record_id` (the new version it wrote) | support for the record it wrote |
| tests_pinned | user | `rka-memory tests pin`: `project`, `files` (the user's test and configuration files by content hash), `tests` (each Python test's name and literals), and `left_out`, `too_large` and `links`, files it did not pin | none |
| session_end | runner | `reason`, `tokens_total`, `tokens_before_first_write`, `first_write_seen`; `end_check: due` when a background process still compares the session's tests with its start | none |
| packet_delivered | runner | `record_ids`: validated records by when they came into force (a rule of the user's by when they last said it), then qualifications, then what is unvalidated or on trial; what the user's own tests and check reported is rendered before the notes, `arm` (gated, stated, ungated, sourced, notepad, none), `channel` (session_start, prompt, mcp, skills; `hints` in ledgers written before Design v2 layer 2), `omitted_count`, `ledger_revision`, `budget_tokens`, `view_hash` (sha256 of the text the agent received), `tokens`, `status` (how many failed pinned tests and printed messages the start reported), `trial_omitted` (treated records the budget left out) | none |
| record_proposed | model, runner | a `RecordSpec` (`record_id`, `kind`, `content`, `scope`, `falsifier`, `confidence`, `steps`, `acceptance_check`, `depends_on`, `supersedes`, `about`, `refines`, `implements`, `alternatives`, `reason`, `cites`, `claimed_by`, `observed`). The runner proposes what the user's check printed and the command it saw run the tests. The miner's proposals also carry `mined_from_session`, and `restates` when a rule the user stated says another record's rule in other words | none |
| evidence_linked | model, runner | `record_id`, `event_id`, `polarity`, `reason`, and `statement` when it quotes the user or the user's check: `quote`, the words, and `marker`, the standing phrase next to them. The kernel checks both against the event | none (it points at evidence) |
| rung_change | runner | `record_id`, `from`, `to`, `cause_ids`, `reason`, `since`, `acceptance_check` (on L3). Since Design v2 layer 2 a derived audit event: the kernel never reads it | none |
| scope_narrowed | runner | `record_id`, `field`, `value`, `cause_ids`. Written only by the v1 engine; still folded into the record's scope as an applicability condition | none |
| judgment | model, runner | session: `target=session`, `session_id`, `field`, `value`, `judge`; record: `target=record`, `record_id`, `field`, `value`, `applies`, `judge` | none |
| cost | runner | `component` (miner, gate), `session_id`, `tokens`, `seconds`; a miner cost also names `from` and `through`, the first and last event its prompt covered. With `unread` (`rules`, `lessons`) it names the replies that could not be read: it then covers nothing, and a later run asks for them again, unless `gave_up` is true or an earlier run covered these events | none |
| workspace_reset | runner | `path`: a project path a test harness removed between sessions as housekeeping; file-change detection skips a write to that path made before the reset | none |
| check | runner | `check`, `passed`. Citations and falsifiers (`citation`, `falsifier`): `record_id`, `paths`, `anchors`, `path`, `quote`. Modification checks of rule 2 (`modification`): `paths` changed, with `added` at session end (and `isolation: due` when a re-run follows), `on` = `write` (one file-tool write), `shell` (the project re-read after any other tool not known to be read-only) or `isolation` (every test re-run alone at session end, with `tests`, `failed` ids and `error`). The user's outcome check (`outcome`, DESIGN_V2 5.3): first `status: due`, then `passed`, with `exit_code` or `error` (and `why`, when it could not start: `not configured` when the user has not set it up, `could not start` for anything else in the way); a trial's outcome. A second `due` with an `error` is no verdict: another session started before the project was copied, or the run ended with 0 without showing that the pinned tests ran. `not_copied` lists files left out of the copy because they could not be read, are no files or vanished meanwhile. Under `hooks.background: spawn` the verdict follows its session's `session_end`. Logged before any label reads it | a failed citation or falsifier withdraws its record, unless the user affirmed it (then it is advice); a passing check never grounds |
| trial | runner | `record_id`, `arm` (treated or withheld), `q`, `coin` (the draw from `sha256(session, record)`), `cluster` (the record whose coin it shares), logged before the session's packet is built | none |

Grounding weights per kind live in `rka_memory/default.yaml` (`weights`). A kind with no weight never grounds. Model-authored events never ground, whatever the link says.

## Session state

`State` has five fields: `task_class`, `project`, `toolchain`, `model_id`, `user_context`.

- `project`: git root of the session's cwd, else the cwd.
- `toolchain`: detected from files at the project root (`uv.lock` gives `uv`, `package-lock.json` gives `npm`, and so on).
- `model_id`: from the SessionStart payload or the transcript.
- `user_context`: `RKA_MEMORY_CONTEXT`, else `scope.user_context` in config.
- `task_class`: unknown at session start. The first prompt is classified into `scope.task_classes` and logged as a `judgment` event with `target=session`; the projection applies it to the whole session.

## User verdicts

`user_confirm` and `user_reject` must come from a path only the user can drive: the `rka-memory confirm|reject` CLI, or a prompt that starts with `rkm confirm <id>` / `rkm reject <id> <reason>`, which the UserPromptSubmit hook records and blocks from reaching the model. The MCP tools of the same names are callable by the model, so they log a `judgment` (actor model) asking the user to confirm and do not ground anything.
