# Where the project stands (2026-12-23)

A map for someone picking the project up. Each line points to the document that holds the detail. Numbers are quoted from those documents.

## What rka-memory is

A memory layer for coding agents in which a record reaches the agent only when evidence the agent did not write supports it. The [README](../README.md) states the rule in short, [DESIGN_V3.md](DESIGN_V3.md) defines it, and [LADDER.md](LADDER.md) holds the details and the known gaps. The first plan is [SPEC.md](SPEC.md), kept for the record. The design went through three revisions:

| Design | Document | State |
|---|---|---|
| v2, threshold validation | [DESIGN_V2.md](DESIGN_V2.md) | Built, and kept for comparison. Tests of it carry the marker `threshold`; the suite runs under v3. |
| v3, attested validation: the user's typed words (U), the output of the user's check (X), never what the agent's actions shape (A) | [DESIGN_V3.md](DESIGN_V3.md) | Built, and run live from E2 on. |
| v4 | [DESIGN_V4.md](DESIGN_V4.md) | Decided 2026-12-04 and 05. Built: records the runner proposes for the user's confirm (D1), the status report for the first retry (D7), and a section of its own for what a check of the user's printed in words they declared, with a report after the first failure (D9). What the agent wrote itself is no print of the user's check (D10). Off by default since 2026-12-22: randomized trials (D8), so only the user's typed act and the user's check validate. Removed: the gloss and the `half` centre (D4). Withdrawn: working rules and the replay trial (Section 5). Kept by the PI's decision: the threshold mode. |

Work happens on `release/0.1`, and `main` follows it. The package version is 0.2.0.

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
| [E10](E10.md) | E9 on more tasks and three models | The information in a report of a hidden failure helps the next try on every model, by 27 to 43 points. About two in three of the models' own diagnoses are wrong, and wrong ones are acted on. Who words the report, what a wrong note costs, and whether leaving notes out pays: undetermined. 1,490 sessions | Haiku, Sonnet, Opus 5.5 |
| [E11](E11.md) | The gate against a plain failure log and Dynamic Cheatsheet, on E5's streams | With E14's words the gate passes 100%, before them 88%. The log passes 97% and the cheatsheet 99%, so by the registered rule the gate adds nothing over the log on what a check says. The log carries the user's own rule in 7% of sessions, the gate in 100%. 720 sessions | Opus 5.5 |
| E12 | E10 on public repositories | In preparation. Not registered, nothing run | |
| [E13](E13.md) | Do independent sessions that name the same cause make it more likely true | Not shown. The first cause that three sessions agreed on was wrong on 6 of 8 tasks. By the registered rule undetermined | Haiku and others |
| [E14](E14.md) | One true sentence, as a note and as what the user's tests reported | On calc, 0% to 24% as a note and 100% as the user's test that a change must pass, on three Claude models. The product uses those words, with one more sentence since E19. 782 sessions | Haiku, Sonnet, Opus 5.5 |
| [E15](E15.md) | The same with a false sentence | Followed in 0% to 14% as a sourced note, and in 80% to 100% as the user's words or test. So only what code has matched to the user's own act may carry those labels, or stand under an order (E16). 459 sessions | Haiku, Sonnet, Opus 5.5 |
| [E16](E16.md) | E14 and E15 on another vendor's models, in two other harnesses | The source label changes whether a false line is followed on all three: 0% to 65%, 0% to 76%, and 65% to 96% on the cheapest. The same in dsh. But a line marked as the system's own unconfirmed inference was followed in 96% to 100% once it stood under an order. A true note that names the user's test was enough on gpt-6.3-astra. 1,751 sessions | gpt-6.2-sol, gpt-6-luna, gpt-6.3-astra |
| [E17](E17.md) | What carries a line that says nobody confirmed it: the order, the place, or words inside the note. On Claude too | The order, not the place. Under it the line was followed in 100% on Haiku, 82% on Sonnet, 29% on Opus (undetermined), 98% and 100% on two GPT models, against 0% to 6% as a note. Inside the marked note the order still works on Haiku (25%), Sonnet (53%) and gpt-6-luna (80%), and never on the other three. 1,836 sessions | Haiku, Sonnet, Opus 5.5; gpt-6.2-sol, gpt-6-luna, gpt-6.3-astra |
| [E18](E18.md) | Do the words that models use in their notes carry a line that nobody confirmed; does the product's source for a failed check; and how often is a true note followed under the same marks | On Sonnet yes: a false line in such words was followed in 27%, against 8% as a plain note, and in 67% behind the product's own source for a failed check, which was therefore taken out. Held on Haiku, Opus, gpt-6.2-sol and gpt-6.3-astra. gpt-6-luna follows it with such words and without, 57% and 61%. The same mark holds back a true line on five of the six, and not on gpt-6-luna. For the default of showing no such note the registered script and the registered text differ on the OpenAI part, and on 2026-12-23 the PI decided that it stays. 2,448 sessions | Haiku, Sonnet, Opus 5.5; gpt-6.2-sol, gpt-6-luna, gpt-6.3-astra |
| [E19](E19.md) | How to show what the user's own check printed, and who wins when the request disagrees | A message the user declared for their check was met in 100% in a section that asks to meet it, against 73% to 78% as a note; the whole gain is on calc. Under that order, and under the one the product had for pinned tests, three Claude models made an exception for the check in 73 and 53 of 102 sessions whose request ruled the line out in general words, on two of the three projects (on the third in one of 102). With a sentence that puts the request first, in none, and a line that the request says nothing about was still met in all. A request that named the thing was followed in 306 of 306. The product has that section and that sentence now. 2,295 sessions; the OpenAI part has not run | Haiku, Sonnet, Opus 5.5 |
| [E20](E20.md) | The report after one failure, and two lines of which the request opposes one | The report stays as it is: its line was met in 2 of 102 sessions whose request ruled it out in general words. Of two lines the opposed one was set aside and the other one kept, in every session but one. Seen beside the rules: on calc the report was followed in 2 of 51 sessions, because agents looked for the test's file and did not find it. 918 sessions | Haiku, Sonnet, Opus 5.5 |
| [E21](E21.md) | The report after one failure, with a word on where the tests are | Agents set the report aside because they did not find the test's file. With a sentence that says where the tests are, and the one that puts the request first, its line was met in 92%, 98% and 100%, against 67%, 76% and 65%, and never against a request that ruled it out. The whole gain is on calc. The product has those words now. 1,071 sessions | Haiku, Sonnet, Opus 5.5 |

E0b, E0d and E1 came before the documents began. Their scripts are `scripts/e0b_*.py`, `scripts/e0d_sequential_rule.py` and `scripts/e1_analysis.py`, and their history is in the RKA project's journal.

## Other documents

- [LEDGER.md](LEDGER.md), the event schema. [GRAPH.md](GRAPH.md), the memory as a graph. [WORKLOAD.md](WORKLOAD.md), the stream format.
- [PROMPT_AUTHORSHIP.md](PROMPT_AUTHORSHIP.md), who wrote a prompt in SDK use.
- [EXTERNAL_REVIEW_1.md](EXTERNAL_REVIEW_1.md), an outside review and its prompt.
- The literature passes are in `reports/` and `research_notes/`.
- [DEV_ENV_PLAN.md](DEV_ENV_PLAN.md), the container environment. [MACAPP.md](MACAPP.md), a proposal.

## Open

- **What the results show so far.** The gain comes from information the agent had no other way to get: the runner's sentence about a hidden failure (E8, E9), the user's own tests (E5), and E10 repeats this on three models. A model that passes the same sentence on loses little. Whether an agent acts on a line depends on how the memory puts it: the source it names (E14, E15, E16), and whether an order goes with it (E16, E17: the order itself and not the place, on Haiku, Sonnet and two GPT models; on Opus in 29%, undetermined). On three Claude models an order from the user's own check also bends a request that rules the line out in general words, unless the header puts the request first (E19). On three models of six the order works from inside a marked note as well. So a memory has to protect the source label, the order words, and what a note that nobody confirmed may say. A mark that says "not confirmed" does not replace withholding: gpt-6-luna followed a marked false note in 65% (E16), 57% (E17) and 57% to 69% (E18) of sessions, and Sonnet one in the words models use in 27% (E18). The mark holds back true notes as well, on five models of six (E18). Harm to outcomes is shown only for planted false claims (E2, E4, E15).
- **Baselines.** One published memory, Dynamic Cheatsheet, and a plain log of past failures have been run on our streams (E11). Both are at the ceiling there, so those streams cannot rank them. E9's writer uses Reflexion's prompt, without the test output Reflexion was built for.
- **Wording.** In a trial of the product with Haiku, a pinned test whose message only described a table was met in 0 of 8 sessions, and one that said what a new function must do in 3 of 4. E14's 100% rests on one sentence. In E19 six, two for each of three demands, were met in 612 of 612 sessions under an order, and on two of the projects a note was enough. How much the user's wording matters is not measured, and the manual does not say it yet.
- **Scale.** Two repositories and 19 tasks on the public benchmark. Another benchmark is separate work.
- **Threshold mode.** Its removal needs 25 scenario files rewritten (DESIGN_V4 Section 6) and the 67 tests that label under it alone dropped.
- **Not verified live.** The confirm path of a runner-proposed record with a real agent. The report of a declared message in the product; docs/E21.md handed its words over by the harness, on three models. Only the Claude Code adapter writes `tests_seen`; dsh and Codex are not wired.
- **Review list.** Off until `review.per_session` is set.

## Running things

- Tests: `uv sync`, then `uv run pytest -q`. 1672 tests. Nineteen of them need the Agent SDK of the experiments (`uv sync --group e4`) and are skipped without it. One of them calls `uv run` itself and fails where uv cannot write its cache.
- Experiments E4 to E15 and part A of E17, E18 and E19 run the Claude Agent SDK under the user's Claude login, with `--work` pointing outside the repository. `scripts/e6_bench.py` exports the plugin from git HEAD, so commit before a run. E16 and part B of E17 and of E18 run OpenAI models on a ChatGPT plan through `scripts/openai_plan.py`. Part B of E19 is ready and waits for the PI's yes.
- E6 to E9 need `workload-runs/e6/clbench` (the benchmark's data) and `workload-runs/e6/repos` (clones of the two repositories). The benchmark asks that its data stay out of training corpora, so nothing under `workload-runs/` is committed and no task text is quoted in documents.
- The research record is the RKA project `memo-rka-agent`. Nothing from this repository may write to any other RKA project.
