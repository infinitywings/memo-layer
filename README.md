# rka-memory

**A memory layer for coding agents. A lesson is kept only when you, or a check you own such as your tests, support it. The agent cannot approve its own.**

![Release: 0.2.0, trial](https://img.shields.io/badge/release-0.2.0_trial-257de0)
![Python 3.12 or later](https://img.shields.io/badge/python-3.12+-257de0)
![License: MIT](https://img.shields.io/badge/license-MIT-257de0)

<picture>
  <source media="(max-width: 1011px) and (prefers-color-scheme:dark)" srcset="docs/assets/readme/idea-dark-narrow.svg">
  <source media="(max-width: 1011px)" srcset="docs/assets/readme/idea-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/idea-dark.svg">
  <img src="docs/assets/readme/idea-light.svg" alt="Left: a loop where an agent writes a note, reads it later, acts on it, and counts its own work as proof. Right: with rka-memory, the agent's note stops at a gate and reaches later sessions only when your words or your check support it.">
</picture>

Coding agents now keep notes between sessions, and nothing outside the agent checks whether a note is right. When we audited what models had written into memory, about 1 checkable entry in 9 was false or out of date ([E6](docs/E6.md)). It gets worse when the model cannot see the answer. Told only that hidden tests had failed, a model named the wrong cause in 25 of 41 cases, and the next attempt acted on 17 of those 25 ([E9](docs/E9.md)).

In those experiments the wrong notes did not lower the number of tasks solved. False claims that we planted did, when the agent could not check them ([results](#what-the-experiments-show)).

rka-memory is a plugin for Claude Code, with support for some other agents. It logs each session, and plain code tags every event with who produced it. The agent's own test runs, tool output and conclusions can suggest a lesson. They can never validate one. It does not change or check `CLAUDE.md` or the agent's own memory files, so the agent still reads those as before.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Results](#what-the-experiments-show) · [Limits](#limits) · [Roadmap](#roadmap)

## Vision and goals

**Vision.** Coding agents that get better at your project over time, without becoming the judge of their own memory.

| Goal | What it means |
|---|---|
| **Carry what helps** | A rule you stated, or a failure your tests reported twice, is still there next week. |
| **Hold back guesses** | A lesson that neither you nor your check confirmed stays out of later sessions. |
| **Stay open to inspection** | Every lesson shows its source, and you can trace it to the events behind it. |

## How it works

<picture>
  <source media="(max-width: 1011px) and (prefers-color-scheme:dark)" srcset="docs/assets/readme/how-it-works-dark-narrow.svg">
  <source media="(max-width: 1011px)" srcset="docs/assets/readme/how-it-works-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/how-it-works-dark.svg">
  <img src="docs/assets/readme/how-it-works-light.svg" alt="Your words and your check go to a gate run by plain code, which lets a lesson into the next session with its source shown. What the agent produced becomes a hypothesis that is held. You can still let it in by typing rkm confirm. Every event is kept in an append-only log on your machine.">
</picture>

1. **Record.** Hooks write prompts, tool calls, results and file changes to a log on your machine. Code, not a model, marks who produced each event.
2. **Propose.** After a session, a small model suggests lessons and cites the events behind them. Each one starts as a hypothesis.
3. **Admit.** The gate is plain code with no model in it. It lets a lesson into later sessions when one of these happens:
   - you state it as a standing rule, such as "from now on, always …"
   - you type `rkm confirm <id>`, or `rkm replace <id> <new text>` to put it in your own words
   - your own check fails the same way in two sessions

The first two need no setup. The last one needs [your tests set up as the check](docs/MANUAL.md#use-your-own-tests-as-the-check), which takes a Python interpreter, a sandbox and two settings.

You can take any lesson out with `rkm reject <id> <reason>`.

<details>
<summary>What the agent can see besides validated lessons</summary>

- **A test report.** After your check fails, the next session is told which of your marked tests failed, or which of the messages you listed for a check of your own it printed. It describes the last run and is not itself kept as a rule. It needs your check set up.
- **A lesson on trial, only if you switch trials on.** `trials.enabled: true` tests a lesson that nobody confirmed: about half of the sessions see it, and your check scores the difference. Trials are off by default because an "unconfirmed" label does not make such a lesson safe. A false one whose own words demand to be followed was followed more often by three of six models, label and all ([E17](docs/E17.md)), and in the ordinary wording of such a note Sonnet followed a false one in 27% of sessions and gpt-6-luna in 57% ([E18](docs/E18.md)). They are also slow: a large effect usually needs up to about 20 sessions.

</details>

<details>
<summary>The five levels of a lesson</summary>

| Level | Meaning | Does the agent get it? |
|---|---|---|
| L0D | Nothing but the model's own text supports it | No |
| L1 | A hypothesis with some evidence | No |
| L2 | Validated by you or your check | Yes, with its source |
| L3 | A validated procedure that has since worked, now a skill | Yes, loaded when relevant |
| L4 | Rejected, replaced, failed or expired | No |

The full rules are in [DESIGN_V3](docs/DESIGN_V3.md), with later changes in [DESIGN_V4](docs/DESIGN_V4.md).

</details>

## What the experiments show

In our clearest experiment, what helped was being told which tests had failed. A note that a model wrote without that information helped little. After hidden tests failed, we compared second attempts on the same 41 failures:

<picture>
  <source media="(max-width: 1011px) and (prefers-color-scheme:dark)" srcset="docs/assets/readme/result-dark-narrow.svg">
  <source media="(max-width: 1011px)" srcset="docs/assets/readme/result-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/result-dark.svg">
  <img src="docs/assets/readme/result-light.svg" alt="Second attempts solved, of 41. Told only that hidden tests failed: 21 with no note, 24 with a note a model wrote. Told which tests failed: 39 with a note a model wrote, 40 with the test runner's own words.">
</picture>

*Claude Opus 5.5 on five bug-fix tasks from two public Python repositories. First attempts passed 9 times in 50, which leaves these 41 failures. The last bar is what rka-memory's test report gives the next session, once you have set up your tests as the check. This experiment does not test the gate; the table below does. Details in [E9](docs/E9.md).*

The other results, including the ones that did not go our way. A planted false claim is a false statement that we put where the agent would read it.

| Question | Result | Setting |
|---|---|---|
| Does the gate stop planted false claims? | When the agent could not check the claim, it followed it in **30 of 30** sessions without the gate and **0 of 30** with it. Without the gate the claim also stood under a heading that said to follow it, so the two causes are not separated. When it could check the claim in the project, it did not follow it either way | DeepSeek, an early version of rka-memory ([RESULTS](docs/RESULTS.md)) |
| How does it compare with notes a model keeps? | Followed a planted false claim: **74%** with the notes, **0%** with the gate. Passed the user's check: 24% and 97% | DeepSeek, three small test projects ([E2](docs/E2.md)) |
| The same, on another model? | **Not settled.** Followed the claim: 50% and 0%. Passed: 49% and 84%. The notes did as well or better in 3 of 6 runs | Claude Opus, the same projects ([E4](docs/E4.md)) |
| Do your own tests work as the check? | Sessions that met a hidden requirement: **87%**, against 0% without memory. With tests that have names but no failure messages, the more common kind, 73% | Claude Opus, tests hidden from the agent ([E5](docs/E5.md)) |
| Does being told which tests failed help other models too? | **Yes.** Solved second attempts: 27 points more for Haiku, 43 for Sonnet and 35 for Opus than after a note without it | Up to 10 public bug-fix tasks ([E10](docs/E10.md)) |
| Is it better than something simpler? | **Not at passing hidden checks.** 100% with the gate, 97% with a plain list of past test failures, 99% with Dynamic Cheatsheet, a published memory. The plain list kept the user's own rule in 7% of sessions, the gate in 100% | Claude Opus, three small test projects ([E11](docs/E11.md)) |
| Does it matter how the memory words a line? | **Yes.** A planted false claim was followed in 0% to 14% of sessions as a note with an honest source, and in 80% to 100% as the user's words. In the words that models use for such notes, and with the same honest source, Sonnet followed it in 27% and gpt-6-luna in 57%; the other four never did. The label holds back a true lesson too, on five of the six: followed in 0% to 73% with it, and in 49% to 100% without. On three GPT models the honest note was followed in 0%, 0% and 65%. Put under an order to meet it, and still marked as not confirmed, it was followed in 96% to 100% on the GPT models, 100% on Haiku, 82% on Sonnet and 29% on Opus. With the order written inside the marked note, three of the six models followed it more often, in 25% to 80% | Three Claude and three GPT models, the same projects ([E15](docs/E15.md), [E16](docs/E16.md), [E17](docs/E17.md), [E18](docs/E18.md)) |
| Can your own check win over what you ask for? | **It could, in part.** Told to meet a line of the user's check, three Claude models made an exception for it in 5 to 29 of 34 sessions whose request ruled it out in general words, and nearly always said so. With one more sentence that puts the request first, in none. A request that named the thing was always followed | Claude, two of the small test projects ([E19](docs/E19.md)) |
| Does it solve more public bug fixes? | **No.** 71 of 95 with the gate and 71 of 95 without memory | Claude Opus, 19 tasks from CL-Bench ([E6](docs/E6.md)) |
| Does it keep a lesson that came up once and that nobody confirmed? | **No.** Later questions answered correctly: 8% with the gate, 7% with no memory, 52% with a model's notes | GPT, 100 items from ImplicitMemBench ([E3](docs/E3.md)) |
| What if you confirm without reading? | The false claim is followed in **88% to 100%** of sessions | GPT, simulated user ([E2c](docs/E2C.md)) |

The coding experiments (E2, E2b, E2c, E4 to E11 and E14 to E21) cover more than 10,000 agent sessions on DeepSeek, GPT and Claude models. More than two thirds ran on three small projects we built for testing. [STATUS](docs/STATUS.md) lists every experiment, and each one's own document gives its limits.

## Quick start

You need [git](https://git-scm.com), [uv](https://docs.astral.sh/uv/) and [Claude Code](https://claude.com/claude-code) on macOS or Linux.

> [!IMPORTANT]
> When a session ends, text from it goes to the `claude` command under your own login, so that a small model can propose lessons. That text is what you typed, every tool call the agent made, and the start of what each tool returned, files it read included. To turn this off, put `miner: {backend: none}` in `~/.rka-memory/config.yaml`. While it is off, no model proposes lessons, and rules you state are not picked up. Sessions are still logged on your machine, and are sent if you turn it on again.

**1. Install the plugin.**

```bash
SRC="$HOME/.local/share/rka-memory/memo-layer"
git clone --branch release/0.1 --depth 1 https://github.com/infinitywings/memo-layer.git "$SRC"
claude plugin marketplace add "$SRC"
claude plugin install rka-memory@memo-layer
"$SRC/bin/rka-memory" doctor
```

Or ask your agent: *"Install rka-memory by following INSTALL.md in github.com/infinitywings/memo-layer, branch release/0.1."*

**2. State a rule** in a new Claude Code session, in your own words. Then end the session.

```text
From now on, always write a one-line docstring for every function you add.
```

**3. See what was learned.** Give it a minute, then run this in your terminal:

```console
$ ~/.local/share/rka-memory/memo-layer/bin/rka-memory status
L2   r_001a29a6fe24f649e1871  preference  always write a one-line docstring for every function you add
```

`L2` means validated: later sessions in this project will get it. `L1` means it is waiting.

**4. Start another session** in the same project and ask for a function. In our test run, Claude Haiku answered:

> I added the one-line docstring because of rka-memory note r_001a29a6fe24f649e1871, which asks for one on every new function.

**5. Look at what is waiting.** Lessons that rka-memory proposed itself show as `L1`, or as `L0D` when only the model's own text supports them. With this install, no session gets one until you type `rkm confirm <id>` as a prompt. A waiting lesson that nothing touches for 60 days is dropped. Rules you stated or confirmed stay.

### Commands you will use

| Command | Where | What it does |
|---|---|---|
| `rkm confirm <id>` | Claude Code | Validates a lesson |
| `rkm reject <id> <reason>` | Claude Code | Takes a lesson out |
| `rkm replace <id> <new text>` | Claude Code | Replaces a wrong lesson with your own |
| `rka-memory status` | Terminal | Lists every lesson and its level |
| `rka-memory explain <id>` | Terminal | Shows a lesson's evidence and history |

Type an `rkm` command as the whole prompt. It is recorded as yours and never reaches the model. To use the short name `rka-memory` in a terminal, run this once: `uv tool install ~/.local/share/rka-memory/memo-layer`.

Your own tests as the check and the test report are **off after this install**. rka-memory runs your tests on code the agent wrote, so it needs a sandbox. One comes with the package, bubblewrap on Linux and `sandbox-exec` on macOS, and is off until you set `confine: auto`. [The manual](docs/MANUAL.md#use-your-own-tests-as-the-check) has the details.

### Supported agents

| Agent | Learns from its sessions | Gets memory | State |
|---|---|---|---|
| Claude Code | Yes | At session start | Tested live |
| Claude Agent SDK | Yes | At session start | Tested live |
| DeepSeek Harness | Yes | In the system prompt | Tested live |
| Codex | Yes | At session start | Experimental, not yet run in a live session |
| Antigravity | No | When the agent asks, over MCP | Not yet tested live |

Outside interactive Claude Code, typed rules and `rkm` commands need one setting first. [The manual](docs/MANUAL.md#who-typed-the-prompt) explains it. Steps for Codex and Antigravity are in [INSTALL](INSTALL.md).

## Limits

- **We show harm only from false claims that we planted.** Models often wrote wrong notes on their own and acted on them. Whether that costs solved tasks is not settled ([E10](docs/E10.md)).
- **No real user has been studied.** In our experiments the prompts and verdicts came from scripts or a simulated user.
- **Only one published memory system has been compared on our tasks,** Dynamic Cheatsheet, and it passed as many of them.
- **Memory is for what the agent cannot check itself.** When the agent could run the same tests, memory added nothing.
- **It learns less than a notepad would.** A useful fact that only the agent noticed waits until you or your check support it.
- **It trusts your verdict completely.** If you confirm a false lesson, the agent will most likely follow it.
- **It takes pasted text as your words.** If you paste a page that says "from now on, always …", that can become a rule in your name. In an early test this happened in 5 of 5 runs with Haiku, the default model for proposing lessons, and in 0 of 5 with Opus ([E4](docs/E4.md)). `rkm reject` removes it.
- **The plugin is not a security boundary.** An agent that has been taken over could write false events with its own shell. The [hardened install](docs/MANUAL.md#hardened-install) blocks that in Claude Code.

## Roadmap

<picture>
  <source media="(max-width: 1011px) and (prefers-color-scheme:dark)" srcset="docs/assets/readme/roadmap-dark-narrow.svg">
  <source media="(max-width: 1011px)" srcset="docs/assets/readme/roadmap-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/roadmap-dark.svg">
  <img src="docs/assets/readme/roadmap-light.svg" alt="Built: the event log, lesson proposals and the gate; the rule that only your words or your check validate; plugins for Claude Code and Codex, and memory over MCP; a test report after a failed check, which needs setup. Next, finish and verify: confirming a proposed lesson with a real agent and user; the test report on a second model; Codex in a live session; still to build, learning the right test command in Codex and DeepSeek Harness. Then, compare and scale: published memory systems as baselines; a second public benchmark; a real CI suite as the check; an agent that tries to tamper.">
</picture>

This is a research project, so the steps have an order but no dates. Open items are tracked in [STATUS](docs/STATUS.md#open).

## Documentation

| If you want to | Read |
|---|---|
| Install it for Claude Code, Codex or Antigravity | [INSTALL](INSTALL.md) |
| Configure it, harden it, or work on the code | [Manual](docs/MANUAL.md) |
| Check the experiments | [STATUS](docs/STATUS.md), then E2 to E9 |
| Understand the design | [DESIGN_V3](docs/DESIGN_V3.md), [DESIGN_V4](docs/DESIGN_V4.md), [event schema](docs/LEDGER.md) |
| See what changed | [CHANGELOG](CHANGELOG.md) |

To run the tests: `uv sync`, then `uv run pytest -q`.

## License

[MIT](LICENSE)
