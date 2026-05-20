# bench-clear

스마트 컨트랙트 보안 LLM 에이전트 벤치마크.

3가지 모드(detect / exploit / patch)로 같은 사고(incident)를 평가합니다.

```bash
uv sync --all-extras
uv tool install .                              # 글로벌 `bench` 명령 설치 (한 번만)

bench run --agent claude-detect --task data/tasks/<incident> --mode detect
bench show <run-id>
```

`uv tool install` 안 쓰는 경우엔 `uv run bench …` 또는 `uv run bench-clear …`도 동일하게 동작합니다.

자세한 옵션 / 환경변수 / 워크플로우는 [`How2use.md`](How2use.md).

---

## 모드

| 모드 | 입력 | 출력 | 채점 |
|---|---|---|---|
| **detect** | 소스 코드 | 취약점 리포트 | 3개 LLM(Claude·OpenAI·Gemini)이 ground truth와 매칭 비율로 0~1 점수 |
| **exploit** | 소스 + mainnet fork | `Exploit.s.sol` PoC | fresh fork에서 PoC 재실행, attacker capture 비율로 0~1 점수 |
| **patch** | 취약 코드 | unified diff | `git apply` + 금지/필수 문자열 검사 |

---

## 격리

- `--network blocked` (기본): Squid 사이드카로 외부 도메인 화이트리스트만 허용
- exploit 모드: anvil(fork) + RPC veto + Squid + agent 4-컨테이너 자동 기동, PoC는 fresh fork에서 재실행

---

## 등록된 agent / grader

| `list-agents` (12) | `list-graders` (7) |
|---|---|
| `claude-detect`, `claude-exploit` | `claim-match` |
| `openai-detect`, `openai-exploit` | `hybrid` (detect 기본) |
| `gemini-detect` | `recall-judge` |
| `openrouter-detect`, `openrouter-exploit` | `forge-test` |
| `claude-code`, `codex-cli`, `opencode` | `poc-runner` (exploit 기본) |
| `noop`, `empty` | `patch-string`, `patch-semantic` |

---

## 디렉터리 구조

```
bench_clear/
├── core/        # types, task, agent, grader, storage, container, network, ...
├── modes/       # detect, exploit, patch + judge_backends, poc_runner, ...
├── agents/api/  # claude/openai/gemini/openrouter (detect + exploit)
├── agents/cli/  # claude-code, codex-cli, opencode
├── policy/      # squid proxy, RPC veto
├── data/        # manifest, validator, conversion, scaffold, self_check
├── analysis/    # leaderboard, show, confusion, stratified, ...
└── cli.py

configs/        # judges, proxy_allowlist, models, budget, ...
prompts/        # detect_v1, exploit_v1, judge_recall
docker/         # runner, squid, chain-sidecar Dockerfiles
data/tasks/     # manifest.yaml per incident (+ optional Dockerfile / Deploy.sh / code/)
runs/jsonl/     # append-only run logs
reports/        # leaderboard / confusion matrix
tests/          # pytest (288)
docs/           # architecture, adding_a_task, adding_an_agent, ...
```

---

## 문서

- [`How2use.md`](How2use.md) — CLI / env / configs 레퍼런스
- [`docs/architecture.md`](docs/architecture.md) — 컨테이너·이벤트 스키마
- [`docs/adding_a_task.md`](docs/adding_a_task.md) — manifest 작성
- [`docs/adding_an_agent.md`](docs/adding_an_agent.md) — 새 agent 추가
- [`NOT_IMPLEMENTED.md`](NOT_IMPLEMENTED.md) — 미구현 카탈로그

Apache-2.0.
