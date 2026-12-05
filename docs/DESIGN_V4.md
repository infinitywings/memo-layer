# rka-memory v4: three ways to check a record (proposal)

Status: a proposal, written 2026-12-04 after E6. Nothing here is built. Section 8 lists the decisions that are the PI's.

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

A record is a prediction that a later session will rely on. What matters is how that prediction can be checked, and by whom. There are three ways, and each one fixes what the layer does with the record.

| Way to check | What it covers | If the record is wrong | Evidence that validates | Delivery |
|---|---|---|---|---|
| **Attested** (v3, unchanged) | The user's typed words. Sentences of the user's pinned tests. | The user or the check says so. | A typed confirm, a checked quote, the same sentence in two sessions. | Always, with its source. |
| **Observed** (new) | What the runner itself saw work in this workspace, such as the command that ran the tests. | The agent finds out at once, at the cost of a few steps. | The runner's own parse of the event. No model text. | Always, as a hint, until the runner sees it fail. |
| **Tested** (changed) | Everything a model wrote in its own words, working rules included. | Nobody finds out. Outcomes drift, or cost rises. | Outcomes with and without the record. | Not before it is promoted. |

The gate is for what the consuming agent cannot check. v3 applied it to everything a model touched, which charged the second row a toll it does not need and gave the third row an instrument that cannot finish.

The class is decided by code, as in v3. A record is observed only when the runner rendered its text from events it parsed. It is never observed because a model said so.

## 4. Observed records

**Data shape.** A `record_proposed` event by the runner, like a pinned-test sentence. Its content is rendered from two events of one session: a test invocation that collected nothing or errored, and a later one that ran tests. The text is the two command lines and the counts, nothing else.

**Rules.**
- Proposed when a session shows that contrast. Delivered from the next session, in the same project, under the header for hints.
- An eligible command is a configured test runner, with environment variables from a short allowlist and a `cd` into the project. Anything else proposes nothing. A poisoned session must not be able to store an arbitrary command for later sessions to run.
- The runner never executes the command. It watches. When a later session runs the same line and no test runs, the record goes to L4.
- The source clause says what was seen and when, and that it was not re-run today.

**Why this is safe enough.** The content is a command the agent already ran in this workspace. A wrong one costs steps and shows itself. RIKA's split and the path-claim numbers in Section 2 point the same way.

**What it leaves out on purpose.** Where the code lives, conventions, anything a file says. A passing citation shows that words are in a file, not that they are true (E2's false claim sat in a workspace file). Those stay tested.

**Check.** Rerun E6's tablib sessions with only this record. It should recover most of the three steps that separate gated from notepad. About 100 sessions, about $35.

## 5. Working rules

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

## 6. What goes

- The gloss (E5 Section 15 proposed it).
- `gate.validation: threshold`. v3 kept it until v3 had run live, which it now has, in E2 to E6.
- `trials.centre: half`.

Live per-record trials stay. They cost nothing measurable in E6 and promoted the right records in E5, where one requirement recurs in every session.

## 7. How to test it

Each stage ends in a check, and the next starts only if it passes. Predictions are registered before each run.

1. **Replay trial on E6's saved runs, about $40.** Three candidate rules: the one the notepad wrote, a placebo of the same length, and a rule that names one task's fix. Prediction: the first is promoted or leads, the placebo is not promoted, the third fails on held-out tasks. This decides whether 5.2 can tell them apart at all.
2. **Observed records on tablib, about $35** (Section 4).
3. **A longer stream, about $500.** Sixty or more issues from two or three repositories, five rollouts, arms none, v3, v4 and notepad. Measures in the order the literature supports: steps and tokens, the share of delivered records that harm by leave-one-out, then solved tasks as a guard. Power is computed from E6's per-task variance before the stream is fixed.

What v4 would claim if these hold: nothing false reaches the agent, setup knowledge arrives without a toll, and a rule the agent wrote is delivered only after outcomes it did not write have favoured it. Section 2 found no published system with a per-rule outcome test for process rules across repositories.

## 8. Decisions for the PI

- **D1.** Build the observed tier, on by default. Recommended: yes, after stage 2.
- **D2.** An unpromoted working rule is withheld (recommended), or delivered with a logged holdback.
- **D3.** Build the replay trial. It runs the agent unattended on a copy of the user's workspace, inside a sandbox, under a spending cap the user sets. Recommended: yes for SDK use, after stage 1.
- **D4.** Remove the gloss, the threshold mode and the `half` centre. Recommended: yes.
- **D5.** Run stage 1 now. Recommended: yes. It is cheap and can stop the rest.
