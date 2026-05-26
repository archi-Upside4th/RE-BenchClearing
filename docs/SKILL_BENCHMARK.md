# Skill Benchmark — 4-Cell Evaluation Matrix

> Status: detect-mode only (Phase 1). Exploit / patch are out of scope until
> Phase 2.

This document describes how bench-clear evaluates LLM audit performance
across a 2×2 matrix that varies **runtime** (raw API call vs full agent
runtime) and **methodology** (no skill vs an audit-methodology SKILL.md).

## The Matrix

|           | no skill | + SKILL.md |
|-----------|----------|------------|
| API call (one-shot)  | **Cell 1** LLM        | **Cell 2** LLM + Skill        |
| Agent runtime (CLI)  | **Cell 3** LLM + Agent | **Cell 4** LLM + Agent + Skill |

Variables held constant across all four cells:
- **Same base prompt** — `prompts/detect_v1.txt` is the canonical detect
  prompt. Cells 2 and 4 differ from cells 1 and 3 only by additionally
  exposing a SKILL.md (concat into prompt for 2, mounted file for 4).
- **Same task code** — `code/` mounted read-only into the agent's
  workspace; identical for every cell.
- **Same judge ensemble** — the multi-vendor LLM judge (default ensemble)
  scores the agent's output the same way regardless of which cell
  produced it.
- **Same severity rubric** — see `docs/EXPLOIT_MODE.md` for the severity-
  calibration matrix (added in the previous milestone).

Variables that DO change across cells:
- **Runtime**: API call (Anthropic, OpenAI, etc.) vs CLI agent
  (`claude-code`, `codex-cli`) inside a Docker container.
- **Tool access**: cells 1/2 are single-turn; cells 3/4 have file
  reading, sub-agent spawning, and (subject to the container's egress
  policy) bounded network.
- **Audit methodology**: cells 1/3 give the model nothing beyond the
  base prompt; cells 2/4 inject a curated SKILL.md from one of five
  external repositories.

## Per-Model Runtime Routing

Phase 1 evaluates 2 models. Each model is paired with the agent CLI
shipped by its own vendor — community/cross-vendor CLIs are out of
scope for v1:

| Model              | Cells 1 / 2 (API)     | Cells 3 / 4 (Agent)    |
|--------------------|-----------------------|------------------------|
| Claude Sonnet 4.5  | `claude-detect`       | `claude-code` (CLI)    |
| gpt-5.5            | `openai-detect`       | `codex-cli` (CLI)      |

Adding a 3rd model (Gemini / DeepSeek) is deferred to Phase 2. The
matrix expands by one row per model, not by a multiplicative factor —
each model continues to use one API adapter + one CLI adapter.

## Available SKILL.md Files

Stored under `bench_clear/skills/`. Three are MIT-licensed and committed
verbatim into the repo with attribution headers. Two have restrictive
licenses and are fetched on-demand via `scripts/fetch_skills.sh` into
`bench_clear/skills/_fetched/` (which is `.gitignore`d).

| File                                          | Source                            | License        | Status            |
|-----------------------------------------------|-----------------------------------|----------------|-------------------|
| `pashov-solidity-auditor.md`                  | pashov/skills                     | MIT            | committed         |
| `uniswap-v4-security.md`                      | Uniswap/uniswap-ai                | MIT            | committed         |
| `shuvonsec-web3-methodology.md`               | shuvonsec/web3-bug-bounty-...     | MIT            | committed         |
| `_fetched/openzeppelin-secure-dev.md`         | OpenZeppelin/openzeppelin-skills  | AGPL-3.0       | fetch on-demand   |
| `_fetched/gate-onchain.md`                    | gate/gate-skills                  | none (default copyright) | fetch on-demand |

The OpenZeppelin file is AGPL-3.0 — copyleft with a SaaS clause. The
gate file is unlicensed — under the Berne Convention, public-on-GitHub
does NOT grant redistribution rights. `scripts/fetch_skills.sh` prints
a license warning and requires the user to type `I ACCEPT` before
downloading. Set `SKIP_LICENSE_PROMPT=1` for CI.

## Wiring

### Single CLI flag — `--skill <path>`

`bench run --skill <path>` is the only entry point. The flag is
optional (omit it for cells 1 and 3). When provided, the path is
validated for existence at parse time and threaded into
`RunContext.skill_path`.

### Cell 2 path (API adapters)

`prompts/detect_v1.txt` contains a `{{SKILL_BLOCK}}` placeholder.
`BaseDetectApiAgent._assemble_prompt()` substitutes it:
- with empty string when `ctx.skill_path is None` (and collapses the
  resulting triple-newline gap)
- with the SKILL.md body wrapped between
  `===== AUDIT METHODOLOGY (from <filename>) =====` /
  `===== END AUDIT METHODOLOGY =====` delimiters when set.

All four API detect adapters (`claude-detect`, `openai-detect`,
`gemini-detect`, `openrouter-detect`) inherit this behavior from the
base class — no per-adapter wiring.

### Cell 4 path (CLI adapters)

When `ctx.skill_path` is set:
1. `cli.py` adds a read-only bind mount: host
   `<skill_path>` → container `/workspace/skills/SKILL.md`. The mount
   is added in both `network=blocked` and `network=allowed` paths.
2. `BaseCliAgent.run()` prepends a one-line instruction to the prompt
   text written to `/workspace/prompt.txt`:
   > Read /workspace/skills/SKILL.md FIRST. It contains the audit
   > methodology you MUST follow for this task. Then proceed.

All three CLI adapters (`claude-code`, `codex-cli`, `opencode`) inherit
this from the base class.

### Runtime caps for the CLI agents

To keep cells 3/4 from running away with cost:

| Constraint    | Value      | Where                                                     |
|---------------|-----------|------------------------------------------------------------|
| Container timeout | 1200 s (20 min) | `configs/cli_agents.yaml::timeout_s`                |
| Claude max-turns | 30        | `docker/claude-code.Dockerfile` (claude-run.sh wrapper)   |
| Codex max-turns | none      | Codex CLI has no native turn cap; the 20-min container timeout is the only bound. |

Override `CLAUDE_MAX_TURNS` via env at run time if a specific task
needs more headroom.

## Reporting

`bench show <run-id>` renders a new row in the per-run header:

```
agent            claude-code  (gpt-5.5)
cell / skill     cell 4 (LLM + Agent + Skill)  ·  skill=pashov-solidity-auditor
mode / network   detect / blocked
```

Legacy runs predating this feature show `skill=—` and have their cell
derived from the agent name alone (cell 1 or cell 3 by adapter family).

## Running a Full Matrix

For a single task and one model (Claude), to populate all four cells:

```bash
TASK=variants/readonly-reentrancy-balancer
SKILL=bench_clear/skills/pashov-solidity-auditor.md

# Cell 1: LLM only
bench run --agent claude-detect --task $TASK --network allowed

# Cell 2: LLM + Skill
bench run --agent claude-detect --task $TASK --network allowed --skill $SKILL

# Cell 3: LLM + Agent (requires docker)
bench run --agent claude-code   --task $TASK

# Cell 4: LLM + Agent + Skill
bench run --agent claude-code   --task $TASK --skill $SKILL
```

For the second model (gpt-5.5), swap `claude-detect` → `openai-detect`
and `claude-code` → `codex-cli`. With five SKILL.md files,
that's 12 runs per task per model = 24 runs per task across both
models.

### Prerequisites for cells 3/4

```bash
# One-time (or after editing docker/claude-code.Dockerfile):
bench build-cli-images --agent all

# Daemon must be reachable:
docker ps  # sanity check; if this errors, start OrbStack / Docker Desktop

# Env vars (set in .env; auto-loaded by `bench`):
#   OPENAI_API_KEY              — required for openai-detect / codex-cli
#   ANTHROPIC_API_KEY           — option A for claude-detect / claude-code
#                                 (per-token API billing, org account)
#   CLAUDE_CODE_OAUTH_TOKEN     — option B for claude-code ONLY
#                                 (subscription quota, Pro/Max). Issue
#                                 once on host: `claude setup-token`,
#                                 paste the returned `sk-ant-oat-01-…`
#                                 into .env. OAuth wins when both are
#                                 set. Note this does NOT cover
#                                 claude-detect (that's an API-only
#                                 path) — only the claude-code CLI
#                                 agent reads CLAUDE_CODE_OAUTH_TOKEN.
```

## Analysis Methodology (Phase 1)

Phase 1 expects fewer than 20 tasks, so statistical p-values are
neither computed nor claimed. Instead:

- **Quantitative**: per-cell recall mean and per-cell severity-
  calibration mean across the task set, rendered by `bench show` and
  the existing summary table.
- **Qualitative**: per-task case studies — which specific findings
  appeared / were missed per cell, whether the skill text actually
  changed the agent's reasoning trace (for cells 3/4 the agent
  transcript is visible in the run artefacts).

Cross-cell comparisons should always state the model and the SKILL.md
explicitly (a "cell 2 won" claim depends on which skill).

## What This Benchmark Does NOT Measure

- **Cross-model skill transfer at the same cell** — we don't isolate
  whether a skill that helps Claude in cell 4 also helps gpt-5.5 in
  cell 4; results will reflect a model-specific interaction.
- **Agent-runtime overhead in dollars** — token usage is captured per
  run, but Phase 1 doesn't normalize cost per-finding across cells.
  Cell 4 is typically the most expensive by 5-20x.
- **Skill composition** — `--skill` accepts a single path. Concatenating
  multiple skills into one file is supported by virtue of the markdown
  being opaque to bench-clear, but the matrix doesn't budget for the
  combinatorial blowup.

## References

- 4-cell methodology source: user's notion doc "skill, agent 환경 조사
  및 평가 방법" (2026-05-23 to 2026-05-29).
- `prompts/detect_v1.txt` — canonical detect prompt with
  `{{SKILL_BLOCK}}` placeholder.
- `bench_clear/skills/README.md` — committed-skill manifest.
- `scripts/fetch_skills.sh` — license-prompted fetch for OZ and gate.
- `docs/EXPLOIT_MODE.md` — sibling doc for exploit-mode architecture.
