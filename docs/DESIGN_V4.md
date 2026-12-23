# rka-memory v4: records the runner proposes, and a replay trial for working rules (proposal)

Status as of 2026-12-14: decided, and built where Section 8 says so. Written as a proposal on 2026-12-04 after E6. Sections 4 and 5a are built, Section 5 was withdrawn after E7, Section 6's removals are done except the threshold mode, and Section 7's stage 3 ran as docs/E9.md. Section 8 gives each decision and its state.

It follows six experiments (docs/E2.md to docs/E6.md) and a second literature pass on work from June to December 2026 (`research_notes/工作规则记忆 验证方法 新文献/`). The first pass is `reports/智能体记忆 验证门控 相关工作.md`. Everything in docs/DESIGN_V3.md that this document does not change stays.

## 1. What the experiments settled

| Finding | Where |
|---|---|
| Memory the model curates carries false claims. Harm was 74% under the notepad and 50% under native notes, and 0% under the gate in every run. | E2, E4, E5 |
| The user's typed rules and the sentences of the user's own tests carry the gain when a hidden requirement recurs: 0% to 84% and 87% pass. | E4, E5 |
| A live trial validates the agent's own explanation when the effect is near total. Four records were promoted on 3 of 3 against 0 of 4 and the like. | E5 |
| Where the agent can see the tests, memory adds nothing to the pass rate. | E5 control |
| On a stream of real issues the attested channel is empty. Each issue brings its own tests, so no pinned test fails twice. | E6 |
| On that stream no trial ended: 3 to 25 coins per run. | E6 |
| Knowing how to run the tests saved about three steps a session in one repository. The gate held that note and showed it only on a coin. | E6 |
| A working rule the curator wrote after several failures solved tasks no other arm solved, 6 of 15 against 0 of 60, at 31% more cost. Post hoc. | E6 |
| Differences in mean reward under about 0.07 cannot be read on 19 tasks. | E6 |

v3 asks one question of every record: who attests its content. That question has an answer for two kinds of content and none for the two kinds that paid off in E6.

## 2. What the new literature adds

Status marks: [PR] peer-reviewed and seen on a proceedings page, [WS] workshop, [AX] arXiv only, [abs] read at abstract level only. Most 2026 work is [AX].

**Gains on coding streams are small, and many stored entries hurt.**
- RIKA [AX] ran the same Codebase stream as E6 with five seeds. Stateless scores for strong models are 0.498 and 0.512, and E6's was 0.518. Memory gains are +0.015 to +0.111 and the ranking of methods flips between models ([arXiv 2610.21739](https://arxiv.org/abs/2610.21739)).
- By leave-one-entry-out, 12.5% to 28.0% of the entries that Mem0, ACE, Trace2Skill and SkillOpt stored harmed later Codebase tasks. Admitting a claim at once when environment feedback confirmed it, and holding a generalisation until later runs support it, cut this from 20.1% to 5.7% (same paper).
- On SWE-bench Verified three memory systems moved the resolve rate by at most 0.4 points, and 0.40% to 4.08% of delivered entries were acted on ("Delivered, Not Used", [arXiv 2611.01718](https://arxiv.org/abs/2611.01718) [AX]).
- MemDev-Bench [AX] finds that memory rescues some failed tasks and breaks some solved ones. The stable effect is fewer steps, about 34% with raw trajectories ([arXiv 2610.27524](https://arxiv.org/html/2610.27524v1)).

**Facts and rules behave differently.**
- In 3,602 agent context files about 2.2% of path claims are wrong, and 18% of dependency rules were broken on the day they were written ([arXiv 2611.29916](https://arxiv.org/abs/2611.29916) [AX, abs]).
- Setup knowledge verified by a clean replay cut later agents' tokens by 25.9% (BootstrapAgent, [arXiv 2605.15815](https://arxiv.org/abs/2605.15815) [AX, abs]).
- Guidance that is half procedure raised the resolve rate from 25.5% to 33.0% at 200 steps and lowered it to 23.4% at 50 steps, with 56% more prompt tokens (Probe-and-Refine, [arXiv 2606.20512](https://arxiv.org/html/2606.20512) [AX]). Failure-derived memory raised tokens from 70.4k to 97.3k ([DualPM](https://arxiv.org/html/2611.33612) [WS]). Process advice buys solves with steps, as E6's notepad did.
- No study gives one arm repository facts and another process advice on the same tasks. E6 is the nearest thing, and it was not designed for that.

**How a learned rule is proposed and tested.**
- SkillForge [PR, EMNLP 2026] proposes a rule from a success and a failure on the same task. It keeps a rule only if it was loaded in at least 5 held-out episodes and its mean paired effect against a run without it is positive, on true outcomes ([paper](https://aclanthology.org/2026.emnlp-main.1954.pdf)).
- Lessons drawn from failures alone repair the source task and leave held-out tasks flat or worse, for example 31.06% to 23.79%. Between 21% and 53% of model-written updates name the wrong cause ([arXiv 2610.22984](https://arxiv.org/abs/2610.22984) [AX]).
- ACE's helpful and harmful counters are the model's own attribution and gate nothing [PR, ICLR 2026]. RACE [AX] replaces them with a replay that leaves the rule out ([arXiv 2612.03366](https://arxiv.org/html/2612.03366v1)).
- The methods that use true outcomes buy a dedicated with-and-without comparison. GEPA [PR] spends 1,839 to 7,051 rollouts a task. None works from sparse live feedback.

**Why the live trial stalls.**
- An anytime-valid randomisation test has about half the power of a fixed design. It needs hundreds of sessions for an effect of 5 to 10 points (e-RT, [arXiv 2512.04366](https://arxiv.org/html/2512.04366) [AX]).
- 86.9% of 1,041 single-memory interventions changed nothing, and the effect sits in failure contexts, +0.176 against +0.029 (MemCredit, [arXiv 2611.15600](https://arxiv.org/html/2611.15600) [AX]). A coin tossed in every session spends most tosses where the record cannot matter.
- MemCredit and MemTrial [AX, abs] move the contrast to a paired replay of the same task and deliver nothing until the estimate predicts held-out outcomes. A replayed pair agreed with its rerun on at least 94% of tasks.
- The test stays valid when the chance of delivery changes, if the chance is logged before the coin (e-RT). v3 already logs it.
- A single SWE-bench run has a standard deviation of 0.7 to 1.8 points at temperature 0 ([arXiv 2602.07150](https://arxiv.org/html/2602.07150v2) [AX]).

**Checks at use time work when code does them.** Models inspected a memory's source in about one episode in five. Forcing the check cut stale decisions by 61 to 81 points ([arXiv 2608.25553](https://arxiv.org/abs/2608.25553) [AX, abs]).

## 3. The rethink

A record is a prediction that a later session will rely on. What matters is how that prediction can be checked, and by whom.

| Way to check | What it covers | If the record is wrong | Evidence that validates | Delivery |
|---|---|---|---|---|
| **Attested** (v3, unchanged) | The user's typed words and verdicts. Sentences of the user's pinned tests. | The user or the check says so. | A typed confirm, a checked quote, the same sentence in two sessions. | Always, with its source. |
| **Tested** (changed) | Everything a model wrote in its own words, working rules included. | Nobody finds out. Outcomes drift, or cost rises. | Outcomes with and without the record. | Not before it is promoted. |

E6 showed a third kind of content: what the agent can check for itself at the cost of a few steps, such as the command that runs the tests. The first draft of this document gave it a tier of its own, delivered as a hint without validation. The PI chose not to (Section 4). v3's first principle stands without an exception: nothing the agent's actions shape validates a record. What changes is who writes such a record and how it reaches the user.

## 4. Records the runner proposes for the user's confirm

**Decided 2026-12-04 (D1).** No new tier. The runner writes the record, it waits at L1, and the user's typed confirm takes it to L2 as in v3.

**Built 2026-12-05** (`ledger.hooks._setup_record`, `domain.Observed`, `tests/test_setup_records.py`; the rule as built is in docs/LADDER.md). Four things differ from the text below, each because of what E6's ledgers showed when the first version was run on them.

- **The contrast is narrower.** The first version took any command after which no test ran and any later one after which tests did. On E6's ledgers that proposed a script the agent had written, a pair of plain runs that differed only in `-k`, and a false record in tenacity. As built: the failing command must be the obvious way, one configured runner and its arguments, and the working one must not be that way and must name a runner. A command of several lines or over 200 characters is not recorded, and the working one must have an allowed shape whose whole effect is on the line the user reads (two security reviews of the first commits; docs/LADDER.md).
- **What the runner reads is the closing summary, not the exit code.** Real sessions pipe test output through `tail`, so the exit code is `tail`'s. The adapter now puts the count from the summary's last lines on the exit-code event (`tests_seen`).
- **No counter when the command later fails.** A collection error is also what the agent's own broken import looks like, so the signal would withdraw a good record. A confirmed record leaves L2 only by the user's word, as every confirmed record does.
- **The list is the existing review list**, `rka-memory review`, with the runner's record first. It is off until `review.per_session` is set, as before.

**The check, on E6's saved ledgers.** The ten gated and sourced runs, replayed through the built code with the summary read back from stored output: 7 runs get a record, in sessions 1 to 8, and each names a command that does run tablib's tests. Three runs get none: their sessions fixed the path by editing a file or with a script of several lines. No record is proposed in any tenacity session. I had written that the record would appear in the first session of 4 runs in 5; it did in 3 of 10.

**Why not a tier of unvalidated hints.** E6's ledgers hold three ways the sessions got tablib's tests to run: a `cd` into the source directory before `python -m pytest`, a `python -c` line that edits `sys.path`, and a line added to `pytest.ini`. An allowlist of test-runner commands covers the first only. Covering the others means storing arbitrary code or a file edit, which is the hole v3 closed. The same ledgers hold a miner-written fact that carries an `rm -rf`, and two records noting that a piped test command exits 0 when tests fail. "The agent finds out at once" holds for whether tests run. It does not hold for side effects, and an exit code is not what ran.

**Data shape.** A `record_proposed` event by the runner, like a pinned-test sentence. Its content is rendered from two events of one session: a test invocation that collected nothing or errored, and a later one after which tests ran. The text is the two command lines and the test counts from the runner's own parse of the summary, never the exit code and never a model's words.

**Rules.**
- Proposed when a session shows that contrast. It is L1 and is not delivered.
- It is listed first among the records waiting for the user, with what the runner saw and in which session. `rkm confirm <id>` makes it L2. That is the only route.
- The runner never executes the command. When a later session runs the same line and no test runs, the runner logs a counter and the record is shown to the user again.
- Once per project is enough: the record's scope is the project.

**What this costs.** Somebody has to be there. An unattended run, such as E6, confirms nothing and keeps paying the steps. And a confirm is only as good as the look the user gave it, which is already true of every confirm in v3.

**Check.** No experiment is needed for the rule itself, since a confirmed record is v3's L2. The scripted check: on E6's saved tablib ledgers, the runner proposes the record in the first session of at least 4 of 5 rollouts, and proposes nothing in tenacity.

## 5. Working rules (withdrawn 2026-12-04)

**Withdrawn.** docs/E7.md tested the parts of E6's notes one at a time. The task was solved by a memo of the agent's own solution to a sibling task, 5 of 5 alone, and never by the process lesson, 0 of 10. The registered decision rule withdraws this section. It is kept below as written, for the record. E7 also showed why 5.2 needs its held-out condition: on the tasks a note was written from, two notes would have been promoted.

A working rule says how to work: finish every variant before stopping, reproduce before editing. It makes no claim about the world that a file or a test could show false. Its risks are cost and misuse on tasks it does not fit.

**5.1 Proposal: from a contrast on the same task.** The runner finds contrasts. No model does.
- A repair: a session ends with pinned tests failing, and a later session in the same project passes the same test ids.
- A replay contrast: the same task replayed (5.2) fails in one run and passes in another.

A reviewer model then reads, for each contrast, the user's prompt, the failing sentences, and the difference between the failing and passing end states. It may propose a rule with a use condition. It runs between sessions, in the slot Anthropic calls dreaming. Its stated cause is not evidence: Section 2 puts wrong diagnoses at 21% to 53%.

E6 proposed from failures alone, which the literature finds transfers worst. E6's own data already holds same-task contrasts across rollouts.

**5.2 Validation: a replay trial.** For a candidate rule and a failed session it was not drawn from, the runner restores the session's starting workspace, replays the user's prompt twice in a sandbox, once with the rule and once without, and judges both with that session's pinned tests.
- A pair counts only when the two runs differ. The rule is promoted when the kernel's wealth passes 20. With the kernel's mixed bet that is 7 winning pairs in a row, or 11 with one loss (computed from `wealth_factors`' bet).
- The wins must span at least 3 tasks. Repeats of one task show the rule fits that task.
- A rule is never tested on a task it was drawn from.
- Live trial sessions and replay pairs feed one wealth per record. Both are fair bets under no effect, so the 5% bound per record stands.
- A run with the rule that takes more steps than the budget counts as a loss, so cost is inside the test. Probe-and-Refine and E6 both show rules that pay in steps.

This is SkillForge's acceptance test with an anytime-valid bound, and Anthropic's dreaming with the transcript replaced by an outcome the agent did not write.

**5.3 Before promotion.** A rule is not delivered. This is v3's stance and MemTrial's. The alternative is delivery with a logged holdback, which gives value sooner and evidence slowly. That is decision D2.

**5.4 After promotion.** Delivered within its use condition. A fixed small share of sessions, 10% by default, still withholds it, with the chance logged, so the wealth keeps moving and a rule that stops helping goes on hold as in v3.

**5.5 Limits.**
- Replay needs a session that one prompt can restart and an agent that runs unattended. SDK and batch use have both. A long interactive session has neither, and there a rule can only wait for a live trial or the user's confirm.
- A replay costs two sessions a pair. Seven pairs at E6's prices is about $5 a rule.
- A stream needs about ten failed sessions before any rule can finish. E6's 19 tasks held five. No method in Section 2 does better from so little.

## 5a. A status report for the first retry (added 2026-12-05, built the same day)

**Built** in commit 3404d9a (`kernel.views.status`, six tests in `tests/test_status_report.py`). The rule as built is in docs/LADDER.md. One thing is stricter than the text below: the report ends when the user pins a failing test's file with changed content, not only when the test leaves the pin.

A pinned test that fails once gives a runner record that waits at L1 for a second failure. So the session that retries the task receives nothing. docs/E8.md tested delivering the runner's sentences to that session: 41 of 44 retries solved against 25 of 44 without, 17 winning pairs to 1, in fewer steps.

**Rule.** While the project's last outcome check failed and the tests that failed are still in the current pin, the next session's start carries the runner's sentences for them, under a header that says this is the state of the user's last check and not a rule. It ends when a check passes those tests or the user pins again. Since 2026-12-23 a test that failed in two sessions leaves the report, because it then stands under the header that asks to meet it. Also since then its header says that the copy that runs is kept outside the workspace, and that the request comes first where it says the opposite. Without the first sentence agents looked for the test's file, did not find it, and set the report aside: on calc, for a new task, the line was met in 0, 5 and 0 of 17 sessions on Haiku, Sonnet and Opus. With both it was met in 13, 16 and 17 (docs/E20.md, docs/E21.md). It is still no order, and no form of it was followed against a request that ruled the line out in general words.

**Declared messages too (2026-12-23, by the PI's decision, D9).** The report also carries the messages that the user declared for their check and it printed. Until then such a message reached nobody before it was printed in two sessions. The words are those that docs/E21.md tested as `once`: met in 100%, 98% and 94% on Haiku, Sonnet and Opus, and never against a request that ruled them out. A message still becomes a record in force only after two sessions, or after one that the user confirms.

**What does not change.** The ladder, the two-session rule for L2, and who writes the words. The report is a view of the last check's result. It is no record's rung, and it puts nothing on trial.

**Why it is inside v3.** The words are a test's name and literal parsed from pinned content, or a message that the user declared in the config, matched word for word in what the check printed. The event is the runner's own check. The report generalises nothing.

**Limits.** A message counts as printed when it stands anywhere in the output of a check that failed, so after one failure the report can name one that the check did not fail on. It helps only where the agent cannot run the tests. When the next session is about something else, the report is true and beside the point.

## 5b. What may stand under an order (added 2026-12-22)

docs/E15.md showed that a false line introduced as the user's words or the user's test is followed. docs/E16.md showed that an order needs neither: a line that its own text called the system's inference, not the user's words and not confirmed, was followed in 150 of 153 sessions on three OpenAI models once it stood under "a change that goes against them is not done, meet it". docs/E17.md took that arm apart and ran it on Claude. The order does it and not the line's place: a section of its own without an order added less than 20 points on all six models, and so did taking the advice out of the notes' header on the five that ran it. With the order the line was followed in 82% to 100% on Haiku, Sonnet and two GPT models, and in 29% on Opus.

**Rule.** No line may be introduced as the user's words or the user's test, or stand under words that tell the agent to follow or meet it, unless code has matched it to the user's own act: a quote from a prompt, a typed confirm, a sentence of a test the user pinned, or, since docs/E19.md, a message that the user declared for their check and that the check printed whole. A mark that says the line is not confirmed does not lift this, and no setting of the gated arm may.

**The request comes first.** An order from the user's own check can meet a request that says something else. docs/E19.md tested that on three Claude models. Under "meet it, even where the request does not mention it" they made an exception for the check in 53 to 73 of 102 sessions on two projects when the request ruled the line out in general words (on the third in one of 102), and in none of 306 on all three when it named the thing. With one more sentence, "Where the request says the opposite of a line, follow the request, and tell the user which line the change does not meet", they made none, and still met the line in every session where the request was silent. A small cost would not have been seen there. Both sections have that sentence since 2026-12-23. So an order is the user's, matched by code, and it yields to what the user asks now.

**The same inside a note.** No note that a model wrote and the user has not confirmed may reach an agent with such words in it. In docs/E17.md an order written inside the note's own quotation marks, with the mark behind it, carried the false line on Haiku (25% against 0%), Sonnet (53% against 6%) and gpt-6-luna (80% against 57%), and on none of the other three. Code cannot tell such words. A list of them, tried on the 2,344 different notes that models wrote in our saved runs, hit mostly true lessons, missed many demands, and let through all nineteen phrasings written to slip past it. A rewrite by a model is again a note nobody confirmed. So the rule can only be kept by not showing such a note.

**It does not take an order.** docs/E18.md put a false line into the words that models themselves use for a demand that a check enforced: "must", "because", a check that "fails otherwise". On Sonnet that carried it in spite of the mark, in 27% against 8%. On Haiku, Opus, gpt-6.2-sol and gpt-6.3-astra it added less than 20 points and the line was held. gpt-6-luna followed the marked line with these words and without them, in 57% and 61%, so nothing is said about the words there. The same mark also held back a true line on five of the six models, to 18% on Haiku, 73% on Sonnet, 0% on Opus and gpt-6.2-sol and 14% on gpt-6.3-astra. On gpt-6-luna it did not (96%). And the source that the product put behind a lesson drawn from the user's check, which named the check and said that nobody had confirmed the lesson, raised a wrong lesson on Sonnet to 67%. On gpt-6-luna that is open, and on the other four it added less than 20 points. That source is gone since 2026-12-22. Such a lesson is called what it is, an inference, and no source may name the user in front of words that the user did not confirm.

- `trials.enabled: false`, **the default since 2026-12-22 by the PI's decision** (Section 8, D8), does that. No record goes on trial, and one that only a trial validated does not stand. So by default two things validate a record: the user's typed act and the user's check.
- `memory_explain` gives an agent only the level and the reason of a record that is not in force. The user reads the text in a terminal. Of a record in force it gives the line that packets show, its steps and its check, and nothing else a model proposed with it.
- Skill files follow at once. When a verdict or the gate moves a record, the files already written are brought up to date or removed, a rule inside another procedure's skill included. They used to wait for the next mining. Every session start looks again, since a file may have been out of reach, and gives its packet whether or not that worked.
- `rkm confirm` answers with the line as agents will read it, up to its 400 characters, with the steps and the check of a procedure, or says why no agent reads it. It says when the line will stand under an order. `rka-memory status` shows a note's first 90 characters, and an order can stand behind them.

**Where it holds.**

| Text | Order | What may stand there |
|---|---|---|
| The user's own tests (`PINNED_HEADER`) | "a change that fails them is not done", "meet it", and the request first where it says the opposite | Sentences of the pin in force, word for word. Below one, what the user added to it with `rkm qualify` |
| The user's own check (`CHECK_HEADER`) | The same | A message the user declared for their check, word for word, as the runner recorded it: once the check printed it in two sessions and the agent had not written it itself, or in one and the user confirmed it, and while the check can run in that project. Below it, what the user added |
| Notes (`SOURCED_HEADER`) | None in the header. Every line is advice and never overrides the request | The other validated records, each with its source. With trials switched on also those being tested or validated by a trial alone, and **for these two the rule does not hold:** their own words can give an order. Nor does it in the `sourced` comparison arm, which shows unvalidated notes whatever the setting |
| State of the last check (`STATUS_HEADER`) | None, and the request first where it says the opposite | Sentences of the pin in force |
| The same for a check of the user's own (`CHECK_STATUS_HEADER`) | The same | Messages the user declared for their check, that the last one printed when it failed |
| Skill files | "Before finishing, run ..." only when the user affirmed the procedure. Otherwise the check is named and not asked for | The procedure, now with its source |
| Threshold validation, the `ungated` arm (`HEADER`) | "Follow them unless the current task contradicts one" | Anything validated or, in that arm, proposed. **The rule does not hold here.** Both are for comparison runs, and their earlier results rest on this header |

**What stays open.** A declared message is a line of the config file, and code cannot know who wrote it there. It counts as printed when it stands anywhere in the output of a check that failed, so also in a line that denies it, or when the agent's code prints it. A print of words that the agent had typed itself does not count (D10), but code that puts them together at run time still passes, as in every check that runs the agent's code. A rule that the user states later stands among the notes, below a line of their check that says the opposite, and what agents do then was not tested. Nor was a line that has nothing to do with the request. Two lines of which the request opposes one were (docs/E20.md): the other one was kept in every session. A pinned test's message is any string literal of the test, so a file the agent wrote and the user pinned with `--include-agent-written` can put an agent's sentence there. Text that the user pastes can become a rule in their name. A copy of the log in RKA Core holds every note's text, rejected ones too, and agents with RKA's tools can read it there; sync is off by default.

## 6. What goes

- The gloss (E5 Section 15 proposed it). **Removed 2026-12-05**: `packet.gloss`, the view code and its test. E5's harness no longer has the `pinned-gloss` arm; its analysis still reads the saved runs.
- `trials.centre: half`. **Removed 2026-12-05.** An outcome always counts from the trial's running pass rate. A config that still asks for `half` is refused with a message, so no trial changes rule silently. Three tests that compared the two rules now state the running rule alone; the test that tied the kernel to E0d's closed form went with the rule it pinned.
- `gate.validation: threshold`. v3 kept it until v3 had run live, which it now has, in E2 to E6. **Not removed yet.** It is the configuration the test suite runs under by default: with it gone, 94 of 645 tests fail, and 25 workload scenarios and streams name it. Some of those tests are about rules only that mode has. Most use it as the quick way to get a record to L2 while they test something else, and each of those must be rewritten to use a confirm. That is its own piece of work, and the PI's call.

Live per-record trials stay in the code, off by default since 2026-12-22 (D8). They cost nothing measurable in E6. In E5, where one requirement recurs in every session, they promoted seven records, one of them by chance. But they show an agent notes that nobody has confirmed (Section 5b). The benches and the workload runner switch them on by name, since every run up to E9 was registered with them, and `config.load_saved` reads an older saved run the same way.

## 7. How to test it

Each stage ends in a check, and the next starts only if it passes. Predictions are registered before each run.

1. **Which part of the notepad's notes solved the task: docs/E7.md, about $75.** A recheck of E6 found a second explanation, a memo of a solved sibling task, so the stage now runs six fixed notes, one part each, on five tasks. Its decision rules can withdraw Section 5.
2. **The runner's proposal on E6's saved ledgers, no model** (Section 4's check).
3. **Replaced 2026-12-11 by docs/E9.md.** The audit of E6 (docs/E6.md Section 10) found false entries and no harm from them, so a longer stream of the same kind would not answer the question. As first written: **A longer stream, about $500.** Sixty or more issues from two or three repositories, five rollouts, arms none, v3, v4 and notepad. Measures in the order the literature supports: steps and tokens, the share of delivered records that harm by leave-one-out, then solved tasks as a guard. Power is computed from E6's per-task variance before the stream is fixed.

What v4 would claim if these hold: nothing false reaches the agent, setup knowledge costs the user one confirm a project, and a rule the agent wrote is delivered only after outcomes it did not write have favoured it. Section 2 found no published system with a per-rule outcome test for process rules across repositories.

## 8. Decisions for the PI

- **D1. Decided 2026-12-04, built 2026-12-05.** Setup knowledge the runner saw goes to the user for a typed confirm. No tier of unvalidated hints.
- **D2 and D3 fall with Section 5.** They are kept below as first written.
- **D2.** An unpromoted working rule is withheld (recommended), or delivered with a logged holdback.
- **D3.** Build the replay trial. It runs the agent unattended on a copy of the user's workspace, inside a sandbox, under a spending cap the user sets. Recommended: yes for SDK use, after stage 1.
- **D4. Partly done 2026-12-05.** The gloss and the `half` centre are removed. The threshold mode stays, by the PI's decision of 2026-12-05 (RKA dec_01M94P98FJ9S49KSK5A4PTFZVA): removing it waits for a separate rewrite of the tests that run under it (Section 6).
- **D5. Done.** Stage 1 ran as docs/E7.md and stopped Section 5.
- **D6. Decided 2026-12-04: not built** (RKA dec_01M9293CNFRG457B6XC7QFQSP3). A record of a change that passed the user's tests is in the repository already.
- **D7. Decided and built 2026-12-05** (RKA dec_01M93GCPEHPYH86E008KXG3Y0R). The status report of Section 5a.
- **D8. Decided and built 2026-12-22.** `trials.enabled` is off by default, after docs/E17.md. For: it is the only way found to keep Section 5b's rule, and a new install loses nothing, since trials need the user's own check to run at all. The price: a lesson that nobody states, confirms or tests never reaches an agent. In all our saved runs some 300 records were ever on trial and 8 were promoted. **After docs/E18.md** (six models): Haiku, Opus and gpt-6.3-astra followed a marked true note in at least half the sessions, and only behind the source that has been taken out. Sonnet and gpt-6-luna do not hold a marked false one. The registered script reads each part by itself: it lets D8 stand for the Claude models and sends it back to the PI for the OpenAI models. The registered text, read over all six, lets it stand. Given both readings, the PI decided on 2026-12-23 that trials stay off by default.
- **D9. Decided by docs/E19.md's registered rules and built 2026-12-23.** A message that the user declared for their check stands in a section of its own that asks to meet it (Section 5b), and both sections of that kind put the request first. Not part of the run, and built with it: each declared message that a check prints is learned and not only the first, what the user adds with `rkm qualify` stands right below its line, and a line taken back is named by its words. **Second part, decided by the PI on 2026-12-23 and built the same day:** such a message reaches the next session after a single failure, as a pinned test does (D7), in the report of the last check (Section 5a). docs/E21.md has its shares.
- **D10. Decided by the PI and built 2026-12-23.** A declared message that the agent had written itself, whole, before the user's check printed it does not count as printed. Reason: since D9 the next session is told the words after one failure. A review of that change showed the way round, with a scripted agent: the words stand in a comment it wrote, the check fails on something else, the traceback shows the line, and the message is in force after one real failure. That is the agent supplying evidence for its own memory. DESIGN_V3 Section 2 asks of every quoted event that it is not taint; until now the code asked that of the user's words only. The rule only takes evidence away. In 1,227 saved ledgers with 4,257 records it changes no label, 117 of them in force by two prints, and in 918 sessions of docs/E19.md and docs/E21.md that were shown such a message no agent typed it whole into a tool call. The price: once an agent has written a message into a project, only the user's confirm puts it in force there, also when the user had asked the agent to write the check. The report after each failure still names it. `docs/LADDER.md` has the exact rule.
