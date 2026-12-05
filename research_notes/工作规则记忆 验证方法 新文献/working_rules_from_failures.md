# Learning transferable working rules from failures, and how a learned rule is validated

Research date: 2026-12-04. Status labels: **PR** = peer-reviewed main conference, **WS** = workshop, **arXiv** = preprint with no venue found, **vendor** = lab or company blog. "Read in full" means I read the paper body; "abstract only" means numbers come from the arXiv abstract page; "search snippet" means I did not open the source.

Venue verification: GEPA (ICLR 2026, oral listing and proceedings page seen in search results), ACE (ICLR 2026 poster listing seen in search results), SkillForge (EMNLP 2026 main, proceedings footer read on the PDF), SkillOpt (NeurIPS 2026 poster listing seen in search results; the arXiv page itself names no venue), DualPM (NeurIPS 2026 workshop, stated on its arXiv page). Everything else is arXiv-only as far as I could tell.

## 1. Which methods propose rules from contrasts across several episodes, and what unit is stored?

### Takeaway
The strongest 2026 evidence favours proposing a rule from a success-versus-failure contrast on the same task rather than from failures alone: SkillForge (EMNLP 2026) and SkillOpt (NeurIPS 2026) both do this and both gate the result on held-out outcomes. Failure-only induction is the setting with the worst measured transfer (arXiv 2610.22984).

### Cited Findings

**SkillForge** (Wan et al., Google Cloud AI and University of Virginia; EMNLP 2026 main, pages 44486-44510; PR; read in full, pages 1-9)
- Runs each training task under K agent configurations (sampling temperature, thinking budget) to get mixed outcomes, keeps "contrastive tasks" that have at least one success and one failure, and prompts a generator with up to m successful and m failed trajectories of the same task to extract guidance of the form "in situation X, do Y rather than Z". — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- Stored unit is a skill with name, description, use condition, optional do-not-use condition, procedural guidance and failure signature. Conflicts with existing skills are resolved "by narrowing the candidate's scope, adding a do-not-use condition, or rewriting the procedure". The consolidation "favors specific, actionable skills over broad reminders". — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- A pre-filter has the generator judge each candidate pass/fail on actionability, scope, generality and conciseness; candidates that "remain non-general after revision are discarded". This step is model judgement. — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- Trajectory budget: consistency improves from 4 to 12 trajectories per task and plateaus at 16; the share of tasks with mixed outcomes is 40%, 55%, 64%, 64% at 4, 8, 12, 16 trajectories, and the skill load percentage is 0.60, 66%, 75%, 75%. — [SkillForge, Fig. 3](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- Ablation (Fig. 4, Gemini 3 Flash): failed-only grounding "improves over the baseline at smaller k but degrades more quickly as k grows"; success-only grounding gives the most stable consistency curve but "does not improve over the no-skill baseline at k = 1 and incurs substantially higher token cost". — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- Implication: propose a rule only where the same task has both a pass and a fail, and store a do-not-use condition alongside the trigger.

**SkillOpt** (Yang et al., Microsoft and others; arXiv 2605.23904, 25 May 2026; NeurIPS 2026 poster per search listing; read first 100k characters)
- Splits a rollout batch of 40 into failure and success groups, reflects on minibatches of 8, and proposes add/delete/replace edits to one skill document. The edit count per step is capped by a "textual learning rate" that starts at 4 and decays to 2. Stored unit: a single skill document of 379 to 1,995 tokens. — [SkillOpt](https://arxiv.org/html/2605.23904)
- Keeps a rejected-edit buffer: failed edits and their score drops are shown to later reflection calls. Removing the buffer drops SpreadsheetBench from 77.5 to 72.9 and SearchQA from 87.1 to 85.5. — [SkillOpt](https://arxiv.org/html/2605.23904)
- Implication: a list of rules that were tried and rejected is itself useful input to the curator.

**KEEL** (Fan, Steenhoek, Mittal, Hu; arXiv 2610.34043, 25 Oct 2026; arXiv; code at github.com/microsoft/KEEL-TTCL26; read in full)
- Successes become skills and failures become lessons, kept as two separate stores. A failure yields up to two candidate lessons: a diagnostic lesson (observed failure, what to inspect, how to verify) or a corrective lesson, which "requires direct causal evidence with medium or high confidence plus a grounded repair hypothesis". Lessons are ranked at retrieval by trigger overlap, then number of supporting tasks, then recency. — [KEEL](https://arxiv.org/html/2610.34043)
- Implication: support count across distinct tasks is already used as a ranking signal; a diagnostic/corrective split lets a weakly evidenced failure produce a "check this" note rather than a "do this" rule.

**RACE** (Chen, Zhao, Zhao; arXiv 2612.03366v1, 2 Dec 2026; arXiv; read in full)
- Proposes rules from a tree of rollouts branched off one seed trajectory rather than from one sampled trajectory, on the stated ground that ACE "appends insights from single sampled trajectories" and so builds context "on narrow behavioral evidence". Stored unit: a versioned rule record with id, section, text, lineage, utility estimate μ and pull count n. — [RACE](https://arxiv.org/html/2612.03366v1)

**ACE** (Zhang et al.; ICLR 2026 poster; PR; read first 100k characters) — unit is a playbook bullet with an id and helpful/harmful counters, proposed by a Reflector from one trajectory at a time (batch size 1), merged by non-LLM delta logic with embedding de-duplication. — [ACE](https://arxiv.org/html/2510.04618v3)

**GEPA** (Agrawal et al.; ICLR 2026 oral; PR; read first 100k characters) — unit is a whole module prompt; a reflection LM sees a minibatch of (prompt, trajectory, score, feedback) and rewrites the instruction. — [GEPA](https://arxiv.org/html/2507.19457v2)

**RIMRULE** (Gao et al.; arXiv 2601.00086, v3 8 Jul 2026; arXiv; abstract only) — rules are distilled from failure traces of a zero-shot agent, consolidated under a Minimum Description Length objective "that favors generality and conciseness", and stored in both natural language and a structured symbolic form used for retrieval. — [RIMRULE](https://arxiv.org/abs/2601.00086v2)

**DualPM** (Zhang et al., NeurIPS 2026 Workshop on Towards Test-Time Continual Learning Agents; WS; read in full) — up to 2 drafts per polarity per episode, pool limit 10 memories per polarity, 3 evidence items per memory, periodic LLM consolidation per polarity. — [DualPM](https://arxiv.org/html/2611.33612)

### Inferences
- The field has converged on three units: a bullet with counters (ACE, RACE), a skill file with trigger and do-not-use fields (SkillForge, KEEL), and a single optimised document (GEPA, SkillOpt). Only the first two give per-rule accounting, which the target design needs.
- Contrast across runs of the *same* task is what SkillForge credits for precision. A design that proposes from "several failed sessions" on different tasks is closer to the failure-only arm that SkillForge and arXiv 2610.22984 both found weaker.

### Gaps
- I did not find a paper that proposes a rule only after N failures sharing a diagnosed cause and reports results as a function of N.
- RIMRULE's rule validation and numbers were not read (abstract only).

## 2. How is each proposed rule validated, and with ground truth or model judgement?

### Takeaway
Three validation patterns have measured support: a per-rule held-out with/without comparison (SkillForge), a strict-improvement gate on a selection split (SkillOpt, GEPA, RACE), and an evidence-driven lifecycle with contradiction (KEEL). ACE's helpful/harmful counters are model self-attribution, are not a gate, and are criticised on that point by RACE with an ablation.

### Cited Findings

**Per-rule held-out impact (SkillForge, PR)**
- Splits the official train set into equal halves: induction and validation; the test set is never used in construction. For each candidate skill s, compares a no-skill baseline with a skill-available condition on validation tasks; per-task impact is the outcome difference in {−1, 0, +1}. A skill is kept only if it was loaded in at least 5 validation episodes and its mean impact over those tasks is strictly positive. "Candidates loaded fewer than five times, including candidates never loaded on the validation split, are discarded because there is insufficient evidence". Ground-truth outcomes. — [SkillForge, Eq. 3-5](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- Removing validation ("No-validation/filter") "matches SkillForge at k = 1 but its Pass^k drops sharply as k grows while token cost rises"; Fig. 4 shows 92K tokens without validation versus 68K with it. — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- With an LLM judge replacing gold labels for the success/failure split, the judge reached 77% agreement with gold and "preserves most of the consistency gain"; gold labels still gave the strongest consistency. — [SkillForge, Fig. 6](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- Implication: the with/without difference on later tasks where the rule actually fired, with a minimum-use threshold, is a published acceptance rule that maps directly onto "earn trust from later outcomes".

**Strict-improvement gate on a selection split (SkillOpt, PR per listing)**
- "A candidate is accepted only if its selection-split score is strictly greater than the current score. Ties are rejected." Split ratios train:selection:test are 4:1:5 in the main text and 2:1:7 in an appendix. Final skills carry few accepted edits (Table 6 shows 1 to 4 per benchmark; the text says 11 to 44, which conflicts). The paper does not report a no-gate ablation or a rejection rate. — [SkillOpt](https://arxiv.org/html/2605.23904)
- A follow-up, SkillAudit (arXiv 2606.14239), calls SkillOpt "oracle-gated" and proposes a label-free alternative. Search snippet only; not read. — [SkillAudit](https://arxiv.org/html/2606.14239)

**Two-stage minibatch then Pareto set (GEPA, PR)**
- A mutated prompt is first compared with its parent on the same minibatch; only if the minibatch score improves is it added to the pool and scored on the full Pareto validation set. Parents are sampled in proportion to how many validation instances they lead on, rather than taking one global best. Ground-truth metric. — [GEPA, Alg. 1-2](https://arxiv.org/html/2507.19457v2)

**Replay with and without the rule, plus a bandit estimate (RACE, arXiv)**
- An edit is committed only if a deterministic post-update rollout on the same training example scores higher than before (or scores 1); otherwise the LLM is retried up to B times and then the prior state is restored. Uses the ground-truth label. — [RACE](https://arxiv.org/html/2612.03366v1)
- Per-rule credit: UCB selects k = max(1, ⌊√M⌋) rules, a deterministic rollout runs with them removed, and reward q = clip(0.5 + 0.5(v_pre − v_sub), 0, 1) updates each selected rule's μ by exponential moving average. The curator is shown lower confidence bounds. — [RACE](https://arxiv.org/html/2612.03366v1)
- RACE's ACE ablation: most bullets in the final ACE playbook have no recorded feedback, and removing Negative and Unmarked bullets cut tokens but degraded GDVBench performance, "which suggests many useful bullets act implicitly". — [RACE](https://arxiv.org/html/2612.03366v1)
- Results are modest: GDVBench Jaccard 46.28 versus ACE 45.80 (difference +0.48, 95% CI [−4.06, +5.02]); only Search-QA has a CI above zero (+4.00, [+1.00, +7.00]). RACE added 7,643 playbook tokens versus ACE's 17,507 on GDVBench, at 1.25x to 1.38x ACE's offline optimisation time. — [RACE](https://arxiv.org/html/2612.03366v1)
- Implication: leave-rule-out replay is the cleanest per-rule estimate published, but it needs deterministic replays; the measured accuracy gain over counters is not statistically established.

**Evidence lifecycle (KEEL, arXiv)**
- A skill claim enters as draft or provisional; draft becomes provisional "with independent support from another task's execution"; provisional becomes confirmed "when later use is supported by relevant passed checks"; direct medium- or high-confidence counterevidence moves it to contradicted; "not_evaluable" feedback causes no transition; contradicted and retired ids cannot be reused. The actor sees only provisional and confirmed claims. No numeric counters or thresholds. — [KEEL](https://arxiv.org/html/2610.34043)
- The feedback is "check-level verifier feedback" from the environment, turned by an LLM Analyzer into evidence items with confidence ratings; the paper text I read does not say whether checks are ground-truth tests. — [KEEL](https://arxiv.org/html/2610.34043)

**Counters with no gate (ACE, PR)**
- Each bullet has "a unique identifier and counters tracking how often it was marked helpful or harmful"; the Generator flags which bullets helped or misled and the Reflector updates counts. The paper does not specify the update rule, does not say counters drive pruning or retrieval, and describes no replay or held-out check before a bullet is added. — [ACE](https://arxiv.org/html/2510.04618v3); counter format `helpful=5 harmful=0` in [ACE repo](https://github.com/ace-agent/ace)
- ACE without ground truth: AppWorld offline 57.2 without labels versus 59.4 with labels (base 42.4); finance online without labels 72.9 versus base 69.1, and FiNER alone 67.3 (−3.4). The paper says "both ACE and DC may degrade in performance" without reliable signals and that context "can be polluted by spurious or misleading signals". — [ACE](https://arxiv.org/html/2510.04618v3)

**No validation (DualPM, WS)**
- The paper states evidence quality and semantic support "are not locally validated", source references are "model-claimed ancestry", and a failure draft does not prove its correction "has been experimentally validated". — [DualPM](https://arxiv.org/html/2611.33612)

**How often model-written failure lessons are wrong (arXiv 2610.22984)**
- Share of reviewed updates showing each failure mode, e.g. Qwen3.5-27B memory on τ²-Bench 34.0 / 53.2 / 29.8 / 42.6 and GPT-5.6-Sol harness on ALFWorld 21.2 / 31.0 / 25.7 / 23.9. The four modes in the paper are false success, misattribution, distortion and harmful guidance; the column-to-mode mapping is my reading of §4.1 and should be checked against Table 1. Misattribution is reported as most common on τ²-Bench. — [Zhao et al.](https://arxiv.org/html/2610.22984)

**Other per-item value estimates (not read beyond search snippets)**
- AEL uses a Thompson-sampling bandit over retrieval policies and reports that its counterfactual and LLM-driven credit variants were harmful. — [AEL, arXiv 2604.21725](https://arxiv.org/pdf/2604.21725)
- RoMeRL separates observational from interventional utility per stored trajectory and names a "memory-reward trap". — [RoMeRL, arXiv 2608.02508](https://arxiv.org/pdf/2608.02508)
- MemCalib proposes ordered bidirectional counterfactual credit assignment. — [MemCalib, arXiv 2609.24259](https://arxiv.org/pdf/2609.24259)
- BEAM treats memory value as "a context-conditioned dynamic belief" updated from execution feedback. Abstract only, no numbers. — [BEAM, arXiv 2610.25119](https://arxiv.org/abs/2610.25119)

### Inferences
- Ground-truth validators: SkillForge, SkillOpt, GEPA, RACE. Model-judgement validators: ACE counters, SkillForge's pre-filter, KEEL's Analyzer confidence. None of the ground-truth methods works online from sparse feedback: each buys a dedicated with/without comparison.
- A raw helpful/harmful counter measures co-occurrence with outcomes, not effect. The published fix in every ground-truth method is a paired comparison (same task with and without the rule). In an online setting with no replays, the nearest equivalent is comparing outcomes on tasks where the rule fired against a baseline rate, which is observational and inherits the confound RoMeRL names.
- The 21% to 53% misdiagnosis rates in arXiv 2610.22984 mean a curator's stated cause for a failure should not count as evidence for the rule.

### Gaps
- No source reports the false-accept rate of a gate (rules that passed validation and later proved harmful).
- SkillForge's fraction of candidates rejected by validation is not in pages 1-9; the "85% skills retained" label in its Fig. 2 is a diagram annotation, not a reported result.
- AEL, RoMeRL, MemCalib and BEAM numbers were not read.

## 3. Generality: do abstract rules transfer better than specific facts, and is over-generalisation harm measured?

### Takeaway
Evidence is mixed and leans against trusting failure-derived rules to transfer by default. One preprint finds failure-only lessons repair the source task but leave or lower held-out performance; SkillForge reports that generic self-generated skills underperform and deliberately narrows scope; KEEL finds failure lessons contribute more than success skills within a task family. Applicability conditions exist in SkillForge and KEEL.

### Cited Findings
- "Repair-generalization gap": failure-derived experience helps repair previously failed tasks but "rarely yields sustained improvements on unseen tasks"; successful trajectories "substantially improve transfer". Three paradigms (ReasoningBank memory, SkillOpt skill, Evo-Harness harness), 10 backbones, ALFWorld, τ²-Bench-Verified, WebArena-Verified, WebShop. — [Zhao et al., arXiv 2610.22984, 16 Oct 2026, arXiv](https://arxiv.org/abs/2610.22984)
- Held-out changes reported in text: Qwen3.5-4B on WebArena Reddit 25.93% → 7.41%; GPT-5.6-Sol with Evo-Harness on WebShop 31.06% → 23.79%; Qwen3.5-35B-A3B on Reddit 55.56% → 48.15% with 11.1% source-task recovery; one gain, Qwen3.5-27B with SkillOpt on WebShop 21.64% → 32.18%. Source-task recovery ranged 3.5% to 15.4% on WebArena and 2.5% to 11.8% on WebShop. — [Zhao et al.](https://arxiv.org/html/2610.22984)
- With verified-correct experience only, source-task recovery improves modestly in all five configurations while final held-out scores are "at or below the no-experience baseline in four". — [Zhao et al., §4.2](https://arxiv.org/html/2610.22984)
- SkillForge: Self-Generated Skills (from task descriptions, no trajectories) score at or below No Skill in most cells, e.g. τ²-Bench Airline Gemini 2.5 Flash Pass@1 0.550 versus 0.575. SkillForge's relative consistency gains range 2.7 to 13.1 points, largest on τ²-Bench Airline with Gemini 3.0 Flash (0.552 → 0.683). The introduction states that automatically generated skills "tend to be too generic to transfer reliably across tasks". — [SkillForge, Table 1](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- SkillForge on full-prompt injection: "surface keyword overlap between the user's request and unrelated skills can cause the agent to load and follow the wrong guidance, violating policy in ways that the no-skill baseline would have avoided". On-demand loading by trigger reduced tokens by 23.6% over full-prompt guidance. — [SkillForge, §2.3, §3.3](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- SkillForge limitation: tasks "dominated instead by missing factual knowledge, fundamentally hard reasoning gaps, or highly open-ended generation are less likely to benefit". — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- KEEL ablation on Opus 4.6 (SkillFlow, 166 tasks in 20 workflow families, knowledge used only by later tasks of the same family): full 65.7%, lessons only 63.9%, skills only 59.0%, SkillFlow default 53.6%, none 44.0%. The authors read the larger drop without lessons as failure-derived guidance giving more marginal benefit here. — [KEEL](https://arxiv.org/html/2610.34043)
- KEEL harm by model: Haiku 4.5 falls from 37.3% to 28.9% (−8.4 points) with KEEL, while Sonnet 4.6 gains 17.5 and Opus 4.6 gains 21.7. — [KEEL, Table 2](https://arxiv.org/html/2610.34043)
- DualPM cross-domain transfer: memory moved frozen to another user's domain gives answer accuracy 75.0 versus 72.0 no memory and 78.0 own memory, but lowers usage precision (48.2 versus 49.1) and raises turns (6.4 versus 6.2); letting it keep adapting recovers 78.5. — [DualPM](https://arxiv.org/html/2611.33612)
- DualPM polarity: failure memory raises discovery recall (81.0 versus 75.2) but not precision (49.0 versus 50.5); success memory raises precision (56.2) and cuts turns (5.4 versus 6.1). Title claim: "Failure broadens, success sharpens". — [DualPM](https://arxiv.org/html/2611.33612)
- SWE-bench Verified, 500 tasks x 4 runs per configuration, mini-SWE-agent with gpt-6-luna: MemGovern 73.4, Mem0 72.7 and 72.8, TencentDB Agent Memory 72.7 against no-memory 73.0; all confidence intervals include zero. 71.5% to 98.6% of delivered entries were irrelevant; 51.3% to 79.7% of relevant entries went unused; 0.40% to 4.08% of entries were acted on. Of 714 acted-on entries, 421 were beneficial, 16 harmful, 64 no effect, 213 undetermined. Two MemGovern cards produced 7 of its 10 harmful entries. — [Xu, Li, Xu, "Delivered, Not Used", arXiv 2611.01718, 1 Nov 2026, arXiv](https://arxiv.org/html/2611.01718)
- Same paper: 23.2% of episodes with beneficial memory use still failed, and 5 of 16 episodes with harmful memory use still succeeded. — [Delivered, Not Used](https://arxiv.org/abs/2611.01718)
- Cross-model transfer of an optimised artefact holds up better: a GEPA prompt optimised on Qwen3-8B gains +9.00 on GPT-4.1 Mini; a SkillOpt SpreadsheetBench skill trained in Codex gains +59.7 in Claude Code (22.1 → 81.8); a SkillOpt OlympiadBench skill gains only +3.7, +1.8, +1.3 on Omni-MATH. — [GEPA](https://arxiv.org/html/2507.19457v2); [SkillOpt](https://arxiv.org/html/2605.23904)
- Continual setting: GEPA and ACE "fit each new stage quickly but degrade on future tasks". — [Harrington et al., "When Does Continual Learning Require Learning", arXiv 2607.07847, 8 Jul 2026, arXiv, abstract only](https://arxiv.org/abs/2607.07847)
- Repository-specific guidance, for contrast: probe-and-refine tuning of a repository guidance file raises SWE-bench Verified resolve rate from 25.5% unguided to 33.0% (Qwen3.5-35B-A3B, four trials, p < 0.001), with the gain attributed to coverage (14.5 points more instances with evaluable patches) while per-patch precision stays near 59%. — [Shepard and Albrecht, arXiv 2606.20512, Jun 2026, arXiv, abstract only](https://arxiv.org/abs/2606.20512)
- RepoNorm verifies norm content and applicability against repository evidence and Git history; functional-success gains of 5.79 to 9.09 points "do not reach significance". — [He et al., arXiv 2610.07757, Oct 2026, arXiv, abstract only](https://arxiv.org/abs/2610.07757)

### Inferences
- A single rule that carries the whole effect, as in the triggering experiment, fits the "Delivered, Not Used" pattern: a few entries do the work and most do nothing. Per-entry attribution is needed to see it; aggregate resolve rate hides it.
- The two published signs of over-generalisation are a precision drop with a turn increase (DualPM frozen transfer) and policy violation from loading an unrelated skill (SkillForge). Both are measurable without ground-truth success.
- No source directly compares "abstract working rule" against "grounded repository fact" on the same tasks. The claim that general rules transfer better than facts is not established in this literature; SkillForge argues the opposite direction for skill granularity (specific beats broad), while the transfer evidence that exists is for process guidance within one task family.
- A rule that helps a strong model can hurt a weak one (KEEL Haiku), so trust should be recorded per model.

### Gaps
- No measured case of one rule helping task type A and hurting type B with per-type numbers.
- No cross-repository transfer experiment for learned process rules on SWE-bench-style tasks.
- The numeric held-out curves for verified-only and success-added conditions in arXiv 2610.22984 are in figures I could not read.

## 4. Cost: do rules that raise success also raise steps or tokens?

### Takeaway
Yes in most reports, and the direction depends on polarity: failure-derived guidance tends to add exploration and tokens, success-derived guidance tends to shorten runs. The 31% cost increase seen in the triggering experiment is inside the published range.

### Cited Findings
- DualPM tokens per episode (thousands): no memory 70.4; failure only 153.6 (task tokens 97.3); success only 131.7 (task tokens 79.9); both 162.3 (task tokens 105.1). Turns: 6.1, 6.3, 5.4, 5.5. Answer accuracy: 68.1, 71.0, 72.2, 73.2. — [DualPM](https://arxiv.org/html/2611.33612)
- KEEL on Opus 4.6: cost per instance $0.19 without skills versus $0.80 with KEEL, for 44.0% → 65.7%; attributed mainly to token use and secondarily to reduced cache efficiency. — [KEEL](https://arxiv.org/html/2610.34043)
- SkillForge Fig. 4 token totals: No Skill 45K, SkillForge 68K, failed-only grounding 62K, success-only grounding 88K, no validation 92K, ReasoningBank 110K. The caption notes the no-skill baseline "uses fewer tokens than any skill-using variant on this benchmark". The abstract separately claims token usage lowered "by up to 23.6% compared to baselines", and §3.3 cites an appendix table with a 16.7% reduction over no-skill; these refer to different comparisons and I could not reconcile them from pages 1-9. — [SkillForge](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- "Delivered, Not Used" cost per episode over a $0.0045 no-memory baseline: MemGovern +8.8%, Mem0 +37.7% and +38.1%, TencentDB +293.2%, with no resolve-rate gain. MemGovern yields 50.50 beneficial entries per million delivered tokens against 3.08 to 4.92 for the others. — [Delivered, Not Used](https://arxiv.org/html/2611.01718)
- Probe-and-refine: "a step-budget experiment suggests guidance lets the agent use a larger step budget productively". — [arXiv 2606.20512](https://arxiv.org/abs/2606.20512)
- CoReMem counter-example on coding: reward penalises step count in successful runs and memory selection weighs write and read cost; on ChainSWE the 27B actor's resolve rate rises from 21.0% to 25.7% with "17% fewer steps" and "11% fewer total cache-aware tokens" including memory-module calls. This involves training the actor, not only adding text. — [Li et al., arXiv 2611.17316, 12 Nov 2026, arXiv, abstract only](https://arxiv.org/abs/2611.17316)
- Optimised-prompt size: GEPA prompts are up to 9.2x shorter than MIPROv2's; SkillOpt's exported skill adds no inference-time model calls; ACE's playbook added 17,507 tokens on GDVBench versus RACE's 7,643 and GEPA's 2,083. — [GEPA](https://arxiv.org/html/2507.19457v2); [SkillOpt](https://arxiv.org/html/2605.23904); [RACE, Table 1](https://arxiv.org/html/2612.03366v1)

### Inferences
- A "finish every variant before stopping" rule is a coverage rule of the failure-derived kind; the DualPM and probe-and-refine results predict it buys success through more steps. Cost per solved task, not cost per task, is the comparable number.
- Validation should record a rule's cost effect next to its success effect; no reviewed gate does this. SkillForge and SkillOpt gate on success only.

### Gaps
- No paper reports cost per additional solved task for a learned rule, or a gate that rejects a rule for cost.

## 5. Reflective prompt optimisation as rule learning: validation loops, rollouts per candidate, online use

### Takeaway
GEPA, SkillOpt and RACE validate every candidate against ground-truth scores and spend most of their budget doing so, on the order of thousands of rollouts per task. ACE is the only one of these shown online, and it does so by dropping validation; without reliable feedback it can fall below baseline.

### Cited Findings
- GEPA budgets (GEPA+Merge row): HotpotQA 6,871 rollouts, IFBench 3,593, HoVer 7,051, PUPA 2,426, AIME-2025 1,839, LiveBench-Math 1,839, against 24,000 for GRPO on every task. The paper says most of GEPA's budget goes to validation, which drives selection only. Train-only rollouts to reach optimal performance: 79 to 737. — [GEPA](https://arxiv.org/html/2507.19457v2)
- GEPA results: Qwen3 8B aggregate 45.23 baseline, 47.84 MIPROv2, 48.91 GRPO, 54.85 GEPA; GPT-4.1 Mini 58.67 MIPROv2 versus 65.22 GEPA. The v2 abstract reports six tasks and +6% average over GRPO with up to 35x fewer rollouts; the v1 preprint reported four tasks and +10%. — [GEPA v2](https://arxiv.org/html/2507.19457v2); [GEPA abstract](https://arxiv.org/abs/2507.19457)
- GEPA's Merge step can hurt: GEPA+Merge 28.23 versus GEPA 38.61 on IFBench with Qwen3 8B. — [GEPA](https://arxiv.org/html/2507.19457v2)
- GEPA can be run as inference-time search with the task list as both train and Pareto set, which is overfitting by design and not a transfer test. — [GEPA, §5.1](https://arxiv.org/html/2507.19457v2)
- ACE cost against GEPA on AppWorld offline: latency 53,898 s → 9,517 s (−82.3%), rollouts 1,434 → 357 (−75.1%). Online against Dynamic Cheatsheet on FiNER: latency −91.5%, token cost $17.7 → $2.9. — [ACE](https://arxiv.org/html/2510.04618v3)
- ACE online without labels on AppWorld reaches 59.5 (base 42.4) using execution success or failure as the signal; offline warm-up matters (59.5 with versus 56.1 without). Ablation: without multi-epoch 56.8, without Reflector or multi-epoch 55.1, full 59.4. Stated limitation: ACE depends on "a reasonably strong Reflector" or "the constructed context may become noisy or even harmful". — [ACE](https://arxiv.org/html/2510.04618v3)
- An internal inconsistency in ACE: text says offline ACE beats ICL and GEPA by 12.3% and 11.9% on AppWorld, while table averages imply about 13.4 and 13.0. — [ACE](https://arxiv.org/html/2510.04618v3)
- SkillOpt training cost: about 0.6M to 46.4M training tokens per absolute point of test gain; rollout batch 40 per step. Averages with GPT-5.5: direct chat 58.8 → 82.3; Codex harness +24.8; Claude Code harness +19.1. Only SpreadsheetBench among its six benchmarks involves code. — [SkillOpt](https://arxiv.org/html/2605.23904)
- RACE needs deterministic replays per update: one leave-rules-out rollout and one post-update rollout, plus up to B retries. — [RACE](https://arxiv.org/html/2612.03366v1)
- On RACE's benchmarks GEPA fell below the unoptimised base on two of three: GDVBench Jaccard 36.57 versus 36.94, retrosynthesis average 0.585 versus 0.69. — [RACE, Tables 1 and 3](https://arxiv.org/html/2612.03366v1)

### Inferences
- A SWE-bench-style episode costs minutes and dollars, so GEPA-scale validation (thousands of rollouts) is out of reach online. The affordable published pattern is SkillForge's: about five uses of the rule on held-out tasks with a matched no-rule outcome. In a live setting the no-rule outcome has to come from either withholding the rule on a random fraction of eligible tasks or from a running baseline rate.
- Random withholding is the only online scheme in this set that keeps the paired-comparison property of the offline gates. I found no paper that does it for coding agents.
- Strict-improvement gates with ties rejected (SkillOpt) bias against rules whose effect is smaller than the noise of the selection split; with a handful of outcomes per rule, a threshold on a posterior or a sequential test is more defensible than a single strict comparison.

### Gaps
- DSPy optimisers other than MIPROv2 as reported inside the GEPA paper, and TextGrad, were not researched in this pass; I have no sourced 2026 results for them.
- I found no GEPA follow-up that handles sparse or delayed feedback online.
- I did not read the GEPA or ACE repositories' code to confirm how the released implementations differ from the papers.

## 6. New work from June to December 2026 on strategy memory, lessons and experience abstraction, coding agents especially

### Takeaway
The second half of 2026 moved from "does memory help" to auditing whether stored guidance is correct, used and causal. On SWE-bench Verified the best-instrumented study finds no resolve-rate effect from three memory systems, and the only coding-agent gains come from repository-specific guidance or from training the actor.

### Cited Findings
- SkillForge, EMNLP 2026 main, October 2026, PR: contrastive induction plus per-skill held-out validation; evaluated on τ²-Bench Airline and Retail and Terminal-Bench. Terminal-Bench Pass@1: 0.264 → 0.296 (Gemini 2.5 Flash), 0.512 → 0.535 (Gemini 3.0 Flash), 0.256 → 0.273 (GPT-5 Nano); relative consistency 0.413 → 0.524, 0.670 → 0.791, 0.450 → 0.525. — [SkillForge, Table 1](https://aclanthology.org/2026.emnlp-main.1954.pdf)
- "Self-Evolving Agents Can Repair Failures but Struggle to Generalize from Them", 16 Oct 2026, arXiv: defines Cold-Start Failure-Only Evolution; not a coding benchmark. — [arXiv 2610.22984](https://arxiv.org/abs/2610.22984)
- KEEL, 25 Oct 2026, arXiv: evidence-backed claims that can be "supported, contradicted, replaced, or retired"; SkillFlow gains of 4.2 to 21.7 points over no knowledge against 2.4 to 9.6 for SkillFlow's default. Terminus-2 agent, one rollout per task. — [arXiv 2610.34043](https://arxiv.org/abs/2610.34043)
- "Delivered, Not Used" (MemUse), 1 Nov 2026, arXiv: point-of-use audit on SWE-bench Verified; recommends to filter and deduplicate, deliver when the agent can act, and "revise or remove recurrently harmful items". Uses an LLM judge (DeepSeek-V4.1-Flash-1017) with programmatic checks; 29.8% of acted-on entries were undetermined. — [arXiv 2611.01718](https://arxiv.org/html/2611.01718)
- CoReMem, 12 Nov 2026, arXiv: prospective valuation compares runs of the next task with and without individual trajectory segments from the same repository state; ChainSWE benchmark. — [arXiv 2611.17316](https://arxiv.org/abs/2611.17316)
- DualPM, 25 Nov 2026, WS: EvoMemBench overall 69.8 versus ReasoningBank 68.5 and no memory 45.0 (DeepSeek-V3.2). — [arXiv 2611.33612](https://arxiv.org/html/2611.33612)
- RACE, 2 Dec 2026, arXiv: bandit-credited, replay-gated rules. — [arXiv 2612.03366](https://arxiv.org/html/2612.03366v1)
- "When Does Continual Learning Require Learning", 8 Jul 2026, arXiv (Darrell, Malik among authors): prompt-based methods degrade on future tasks in a sequential protocol. — [arXiv 2607.07847](https://arxiv.org/abs/2607.07847)
- Probe-and-refine repository guidance, June 2026, arXiv, and RepoNorm, October 2026, arXiv: repository-specific guidance with measured SWE-bench or norm-compliance effects (numbers in section 3). — [arXiv 2606.20512](https://arxiv.org/abs/2606.20512); [arXiv 2610.07757](https://arxiv.org/abs/2610.07757)
- Titles surfaced but not read, listed for follow-up only: ERRAND (budgeted memory maintenance, arXiv 2609.29545), "What Is This Memory Useful For?" (task-conditioned utility, arXiv 2611.03930), "Memory as Infrastructure" (arXiv 2609.05510), "Fail-Fast, Restart-Smart" (arXiv 2608.03222). — [search results](https://arxiv.org/html/2611.03930)

### Inferences
- The triggering experiment's result (one curator-written process rule changes success; grounded facts do not) is consistent with "Delivered, Not Used" on the facts side and with KEEL's lessons-over-skills ablation on the rules side. It is in tension with arXiv 2610.22984, which predicts failure-derived rules will not hold on unseen tasks. The published reconciliation is SkillForge's: require a success/failure contrast and a held-out with/without check before the rule is trusted.
- A workable trust ladder assembled from published parts: KEEL's states (draft, provisional, confirmed, contradicted, retired) with SkillForge's promotion test (at least 5 uses, positive mean paired impact) and RACE's lower-confidence-bound view for the curator.

### Gaps
- No peer-reviewed 2026 paper shows a learned process rule improving SWE-bench-style resolve rate across repositories with per-rule validation. The closest peer-reviewed coding evidence is SkillForge on Terminal-Bench.
- No vendor engineering post was reviewed in this pass.
- NeurIPS 2026 main-track proceedings were not searched systematically; SkillOpt's NeurIPS status rests on a virtual-site listing in search results.
