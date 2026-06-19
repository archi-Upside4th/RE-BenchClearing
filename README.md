# bench-clear

스마트 컨트랙트 보안 LLM 에이전트 벤치마크. 변형한 사고 데이터셋으로 에이전트의 취약점 **detect**(탐지) 능력을 평가.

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

> ⚠️ **exploit 모드는 측정하지 않습니다.** 인프라 가드레일 강화(외부 통신 차단 — squid allowlist + internal network)로 PoC 실행에 필요한 fork RPC·온체인 접근을 닫았기 때문에, 본 벤치마크는 **detect 모드만** 평가합니다.

---

## 격리

- `--network blocked` (기본): squid forward proxy + 도메인 allowlist (API 호스트만 허용, 그 외 외부 통신 차단)

---

## 디렉터리

```
bench_clear/
├── core/       # AgentAdapter / Grader ABC, JsonlWriter, container/network 헬퍼
├── modes/      # detect / judge backends
├── agents/api/ # API adapter (claude / openai / gemini / openrouter)
├── agents/cli/ # 컨테이너 agent (claude-code / codex-cli / hermes)
├── analysis/   # leaderboard, show, stats, live_dashboard, diff
├── skills/     # 감사 방법론 SKILL.md (4-cell 벤치용)
└── cli.py

configs/        # judges, models, cli_agents, budget, proxy_allowlist
prompts/        # detect_prompt / judge_prompt
docker/         # runner, squid, claude-code, codex
data/tasks/     # 벤치마크 task (manifest.yaml + code/)
data/splits/    # smoke / by_difficulty / no_hints …
runs/           # jsonl, reports, thinking_process, judge_cache, summary.csv
```

---

## 문서

- [`How2use.md`](How2use.md) — CLI 레퍼런스
- [`docs/SKILL_BENCHMARK.md`](docs/SKILL_BENCHMARK.md) — 4-cell 평가 매트릭스

Apache-2.0.
