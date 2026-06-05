# bench-clear

스마트 컨트랙트 보안 LLM 에이전트 벤치마크. 같은 사고를 **detect** / **exploit** 두 모드로 평가.

```bash
uv sync --all-extras
uv tool install --editable .                  # 글로벌 `bench` (한 번만)

bench run --task data/tasks/<incident> --model gpt-5.5                      # LLM 직결 (scaffold 없음)
bench run --task data/tasks/<incident> --agent codex-cli --model gpt-5.5    # scaffold + LLM
bench show <run-id>
```

`--agent` 생략 + `--model` → 모델 LLM-직결(벤더로 에이전트 자동 선택), `--agent` 지정 → scaffold + LLM. `--reasoning-effort`로 effort 조절. 라우팅: OpenAI는 OpenAI 키 · claude-code는 OAuth · 나머지는 OpenRouter 키.

옵션·환경변수·워크플로우는 [`How2use.md`](How2use.md).

---

## 모드

| 모드 | 입력 | 산출물 | 채점 |
|---|---|---|---|
| **detect** | 소스 코드 | 취약점 리포트 | 3-vendor LLM judge가 `must_identify[]`와 매칭 → 0~1 |
| **exploit** | 소스 + fork | `Exploit.s.sol` PoC | fresh fork 재실행, capture 비율 → 0~1 + label(`drained`/`partial_drain`/`reverted`/…) |

---

## 격리

- `--network blocked` (기본): squid forward proxy + 도메인 allowlist
- **exploit 모드**: anvil(fork) + RPC veto + squid + agent 4-컨테이너 자동 기동, PoC는 fresh fork에서 재실행

---

## 디렉터리

```
bench_clear/
├── core/       # AgentAdapter / Grader ABC, JsonlWriter, container/network 헬퍼
├── modes/      # detect / exploit / poc_runner / judge backends
├── agents/api/ # API adapter (claude / openai / gemini / openrouter)
├── agents/cli/ # 컨테이너 agent (claude-code / codex-cli / hermes)
├── analysis/   # leaderboard, show, stats, live_dashboard, diff
├── skills/     # 감사 방법론 SKILL.md (4-cell 벤치용)
└── cli.py

configs/        # judges, models, cli_agents, budget, proxy_allowlist
prompts/        # detect_prompt / exploit_prompt / judge_prompt
docker/         # runner, squid, chain-sidecar, claude-code, codex
data/tasks/     # 벤치마크 task (manifest.yaml + code/)
data/splits/    # smoke / by_difficulty / no_hints …
runs/           # jsonl, reports, pocs, thinking_process, judge_cache, summary.csv
```

---

## 문서

- [`How2use.md`](How2use.md) — CLI 레퍼런스
- [`docs/EXPLOIT_MODE.md`](docs/EXPLOIT_MODE.md) — 4-컨테이너 토폴로지, scoring
- [`docs/SKILL_BENCHMARK.md`](docs/SKILL_BENCHMARK.md) — 4-cell 평가 매트릭스

Apache-2.0.
