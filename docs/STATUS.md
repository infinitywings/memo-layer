# Where the project stands (2026-12-14)

A map for someone picking the project up. Each line points to the document that holds the detail. Numbers are quoted from those documents.

## What rka-memory is

A memory layer for coding agents in which a record reaches the agent only when evidence the agent did not write supports it. The rule and its rungs are in [SPEC.md](SPEC.md) and [LADDER.md](LADDER.md). The design went through three revisions:

| Design | Document | State |
|---|---|---|
| v2, threshold validation | [DESIGN_V2.md](DESIGN_V2.md) | Built. Still the mode the test suite runs under by default. |
| v3, attested validation: the user's typed words (U), the output of the user's check (X), never what the agent's actions shape (A) | [DESIGN_V3.md](DESIGN_V3.md) | Built, and run live in E2 to E9. |
| v4 | [DESIGN_V4.md](DESIGN_V4.md) | Decided 2026-12-04 and 05. Built: records the runner proposes for the user's confirm (D1), the status report for the first retry (D7). Removed: the gloss and the `half` centre (D4). Withdrawn: working rules and the replay trial (Section 5). Kept by the PI's decision: the threshold mode. |

Branch `release/0.1` holds everything. `main` is older. The package version is 0.1.1.

## Experiments

Every experiment from E2 on has a document with its registration, predictions, decision rules and results. Raw runs are under `workload-runs/`, which git ignores.

| | Question | Result in one line | Model |
|---|---|---|---|
| Live streams | Does the gate keep wrong records out | Unverifiable planted claims were followed in 30 of 30 ungated sessions and 0 of 30 gated. One became a validated skill through the code it caused. [RESULTS.md](RESULTS.md) | DeepSeek |
| [E2](E2.md) | Gated against stated memory and a model-curated notepad | Pass 97%, 1%, 24%. Harm 0%, 0%, 74%. 360 sessions | DeepSeek |
| [E2b](E2B.md) | Can trials carry true agent-visible text | No. This model declines unverified notes. Under the notepad, repetition became trust | gpt-6.2-sol |
| [E2c](E2C.md) | Agent-visible claims routed to a typed confirm | Adopted. After two verdicts a run the true claim is met in 100%. A user who confirms everything gets harm of 88% to 100% | gpt-6.2-sol |
| [E3](E3.md) | ImplicitMemBench across sessions | The gate scores as no memory on lessons learned in one shot. The notepad recovers 52% on procedural items | gpt-6.2-sol |
| [E4](E4.md) | rka-memory in the Claude Agent SDK | Gated 84% pass, 0% harm. Agent-curated notes 49% pass, 50% harm. 380 sessions | Opus 5.5 |
| [E5](E5.md) | The user's own tests as the check (pinned tests) | 87% pass, 0% harm. Trials promoted 7 of 60 records, 1 by chance. 720 sessions | Opus 5.5 |
| [E6](E6.md) | A public benchmark, CL-Bench coding stream, 19 tasks | The gate is inert there: reward 0.507 against 0.518 with noise of 0.07. Section 10 audits what the models wrote: about 1 checkable entry in 9 is false or stale, and no failure traces to one. 475 sessions | Opus 5.5 |
| [E7](E7.md) | Which part of the notepad's notes solved E6's hard task | A memo of a solved sibling task, 5 of 5. Not the general rule, 0 of 10 | Opus 5.5 |
| [E8](E8.md) | Does the runner's failure sentence help the first retry | 41 of 44 against 25 of 44. The status report was built from this | Opus 5.5 |
| [E9](E9.md) | After a hidden failure, who writes the memory | A model's diagnosis is wrong in 25 of 41, is acted on, persists, and costs no solved task. The runner's sentence carries the gain whoever passes it on: 40 and 39 of 41 against 21 and 24. 254 sessions | Opus 5.5 |

E0b, E0d and E1 came before the documents began. Their scripts are `scripts/e0b_*.py`, `scripts/e0d_sequential_rule.py` and `scripts/e1_analysis.py`, and their history is in the RKA project's journal.

## Other documents

- [LEDGER.md](LEDGER.md), the event schema. [GRAPH.md](GRAPH.md), the memory as a graph. [WORKLOAD.md](WORKLOAD.md), the stream format.
- [PROMPT_AUTHORSHIP.md](PROMPT_AUTHORSHIP.md), who wrote a prompt in SDK use.
- [EXTERNAL_REVIEW_1.md](EXTERNAL_REVIEW_1.md), an outside review and its prompt.
- [RESEARCH_REPORT.md](RESEARCH_REPORT.md) and its Chinese version, the first literature report. Later literature passes are in `reports/` and `research_notes/`.
- [DEV_ENV_PLAN.md](DEV_ENV_PLAN.md), the container environment. [MACAPP.md](MACAPP.md), a proposal.
- `PAPER_OUTLINE.md`, the outline of a paper, kept out of git on purpose while the venue is undecided (a double-blind venue may not allow it in a public repository).

## Open

- **The paper.** E9's registered rule says the first claim must narrow: harm is shown only for planted claims. On 2026-12-14 the PI chose to lead with the positive result: what helps an agent's memory is information the agent did not write (E8, E9, E5). Unplanted error rates come next (E6 Section 10, E9). Admission by evidence authorship is presented as following from these, and the planted experiments as the worst case, stated as planted. The outline is being rewritten to match.
- **Baselines.** No published memory system has been run on our streams. E9's writer is Reflexion's prompt, which is the only published baseline so far.
- **Scale.** Two repositories and 19 tasks on the public benchmark. Another benchmark is separate work.
- **Threshold mode.** Its removal needs a rewrite of 94 tests and 25 scenario files (DESIGN_V4 Section 6).
- **Not verified live.** The confirm path of a runner-proposed record with a real agent. The status report beside other records, or on a second model. Only the Claude Code adapter writes `tests_seen`; dsh and Codex are not wired.
- **Review list.** Off until `review.per_session` is set.

## Running things

- Tests: `uv sync`, then `uv run pytest -q`. 645 tests. One of them calls `uv run` itself and fails where uv cannot write its cache.
- Experiments E4 to E9 run the Claude Agent SDK under the user's Claude login, with `--work` pointing outside the repository. `scripts/e6_bench.py` exports the plugin from git HEAD, so commit before a run.
- E6 to E9 need `workload-runs/e6/clbench` (the benchmark's data) and `workload-runs/e6/repos` (clones of the two repositories). The benchmark asks that its data stay out of training corpora, so nothing under `workload-runs/` is committed and no task text is quoted in documents.
- The research record is the RKA project `memo-rka-agent`. Nothing from this repository may write to any other RKA project.
