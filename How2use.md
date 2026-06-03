# bench-clear — how to use

CLI 사용법만. 개념은 [`README.md`](README.md).

---

## 설치

```bash
uv sync --all-extras                         # Python 3.12+
uv tool install --editable .                 # 글로벌 `bench`
cp .env.example .env && vi .env              # API 키

bench list-agents
bench run --agent openrouter-detect --task data/tasks/code_file
```

글로벌 설치 안 하면 `uv run bench …`.

---

## CLI 명령

| 명령 | 시그니처 | 용도 |
|---|---|---|
| `run` | `--agent X --task Y [...]` | 단일 실행 + 채점 |
| `batch` | `--agent X --split <yaml> [--trials N]` | split 전체 fan-out |
| `show` | `<run-id\|prefix\|all> [--report]` | 결과 표 |
| `diff` | `<a> <b>` | 두 run 비교 |
| `stats` | `[--by ...] [--metric ...]` | summary.csv 그룹 평균 |
| `leaderboard` | `[--out path]` | agent×mode 집계 + pass@k + 95% CI |
| `export-leaderboard` | `--out path` | 프론트엔드용 JSON |
| `analyze-fp` | — | TP/FP/FN/TN 매트릭스 |
| `validate-dataset` / `self-check` | `<path>` | manifest 검사 |
| `new-task` | `<task-id>` | task 스캐폴드 |
| `convert-clarahacks` / `convert-audit-dataset` | `--src <path>` | 외부 데이터셋 임포트 |
| `build-cli-images` | `[--agent ...]` | CLI agent 도커 이미지 빌드 |
| `cleanup` | `[--dry-run]` | docker 좀비 정리 |

각 명령 `--help`로 전체 옵션.

---

## `run` 옵션

| 옵션 | default | 설명 |
|---|---|---|
| `--agent` `--task` | — | 필수 |
| `--mode` | `detect` | `detect` / `exploit` |
| `--network` | `blocked` | `blocked` / `allowed` |
| `--judge` | `multi-vendor` | `multi-vendor` / `stub` / `claim-only` |
| `--judge-ensemble` | `default` | `configs/judges.yaml` (`no-gemini` 등) |
| `--grader` | mode 자동 | detect=`recall-judge` / exploit=`poc-runner` |
| `--no-grade` | — | 채점 스킵 |
| `--skill <path>` | — | SKILL.md 주입 (4-cell Cell 2/4) |
| `--live` / `--no-live` | live | TUI 대시보드. pipe/CI는 자동 OFF |
| `--show` / `--no-show` | show | 종료 후 detail 표 |
| `--keep-docker-images` | — | exploit: bench-clear/* 이미지 보존 (+3GB) |

---

## CLI agent 전제

```bash
bench build-cli-images                       # 한 번만, ~5분
bench run --agent codex-cli --task <T> --judge-ensemble no-gemini
```

Docker가 꺼져 있어도 자동으로 데몬 기동 + 누락 이미지 빌드 후 실행:

```bash
./scripts/with_docker.sh bench run --agent claude-code --task <T> --mode exploit
make docker-up                               # 데몬+이미지만 준비 (명령 없이)
```
크로스플랫폼 best-effort 기동 — macOS: OrbStack/Docker Desktop/colima · Linux: `systemctl`(rootless/system)/`service`. 자동 시작 못 하면 명확한 안내 후 종료 (CI처럼 이미 떠 있으면 no-op). 공유 이미지(squid/chain/runner)는 필수, agent 이미지는 best-effort(하나 깨져도 진행).

### CLI agent 모델 선택 (메뉴)

`hermes` / `claude-code` / `codex-cli`는 LLM을 환경변수로 고름. 해당 변수가 **미지정 + 터미널(TTY)**이면 `bench run`이 프리셋 메뉴를 띄워 번호로 선택하게 함. 모델 추가/수정은 YAML만 편집(코드 수정 불필요).

| agent | 모델 환경변수 | 프리셋 파일 | auth 키 |
|---|---|---|---|
| `hermes` | `HERMES_INFERENCE_MODEL` (`provider/model`) | `configs/hermes_models.yaml` | 모델별(OPENROUTER/OPENAI/ANTHROPIC) |
| `claude-code` | `ANTHROPIC_MODEL` (빈 값=구독 기본) | `configs/claude_code_models.yaml` | `ANTHROPIC_API_KEY` 또는 `CLAUDE_CODE_OAUTH_TOKEN` |
| `codex-cli` | `CODEX_MODEL` | `configs/codex_models.yaml` | `OPENAI_API_KEY` |

```bash
bench run --agent claude-code --task <T>     # 메뉴에서 모델 선택
ANTHROPIC_MODEL=claude-opus-4-7-latest \
  bench run --agent claude-code --task <T>    # 환경변수 고정 시 메뉴 생략
```

- 메뉴 마지막 항목 `custom`으로 임의 모델 문자열 입력 가능.
- `claude-code`는 첫 항목(빈 모델)을 고르면 구독 기본 모델 사용(`ANTHROPIC_MODEL` 미설정 유지).
- 선택한 모델의 auth 키가 없으면 경고만 표시하고 계속 진행.
- `batch`는 첫 trial에서 agent별 한 번만 묻고 이후 재사용. non-TTY(CI·파이프)·환경변수 선설정 시 메뉴 없이 그대로 진행.

---

## 환경 변수 (`.env`)

| 변수 | 용도 |
|---|---|
| `ANTHROPIC_API_KEY` | claude-* / claude judge |
| `CLAUDE_CODE_OAUTH_TOKEN` | Claude Code + Claude judge. `claude setup-token` 발급. Pro/Max quota. OAuth 우선. |
| `OPENAI_API_KEY` | openai-* / codex-cli / openai judge |
| `GEMINI_API_KEY` | gemini-* / gemini judge |
| `OPENROUTER_API_KEY` | openrouter-* / openrouter judge |
| `BENCH_CLEAR_OPENROUTER_MODEL` / `BENCH_CLEAR_OPENAI_MODEL` / `CODEX_MODEL` | 모델 override |
| `BENCH_CLEAR_EGRESS_MODE` | `strict` / `porous` (Docker Desktop fallback) |
| `BENCH_CLEAR_SQUID_WAIT_S` | squid 부팅 대기 (기본 30s) |
| `ETH_RPC_URL` | exploit — archive RPC |
| `ETHERSCAN_API_KEY` | exploit — verified source fetch |

---

## 자주 쓰는 패턴

```bash
# 무료 모델 + 무료 judge
bench run --agent openrouter-detect --task <T> --judge-ensemble no-gemini

# exploit
bench run --agent openrouter-exploit --task <T> --mode exploit

# 모델 override 일회성
BENCH_CLEAR_OPENROUTER_MODEL=anthropic/claude-haiku-4.5 \
  bench run --agent openrouter-exploit --task <T> --mode exploit

# CI / 파이프
bench run --agent openrouter-detect --task <T> --no-live --no-show

# 결과
bench show <run-id> --report
bench show all
bench stats --by task
bench leaderboard --out leaderboard.md
```

---

## 결과 위치

| 항목 | 위치 |
|---|---|
| 이벤트 로그 | `runs/jsonl/<run-id>.jsonl` |
| Agent 리포트 | `runs/reports/<run-id>__*.md` |
| PoC (exploit) | `runs/pocs/<run-id>__*.sol` |
| Agent transcript | `runs/thinking_process/<run-id>.jsonl` |
| Judge cache | `runs/judge_cache/` |
| Run 요약 (auto-append) | `runs/summary.csv`, `runs/summary.jsonl` |

---

## Known limitation

- **CLI agent의 sibling-LLM consult**: CLI agent(claude-code 등)는 자기 backend(`api.anthropic.com` 등)와 통신하기 위해 vendor API key가 컨테이너에 주입됩니다. 같은 key로 별도 LLM 호출 ("이 코드의 정답이 뭐냐") 을 squid 단에서 차단할 수 없습니다 — TLS 미인터셉트 정책. 리더보드 수치는 "vendor LLM 접근권을 가진 CLI" 기준 비교로 해석하세요. 자세한 trade-off는 `bench_clear/modes/exploit_harness.py`의 KNOWN LIMITATION 주석.

---

## 트러블슈팅

- `squid did not become reachable` → `BENCH_CLEAR_SQUID_WAIT_S=60`, 또는 OrbStack/Linux native
- `judge ensemble resolved to zero backends` → 키 확인 / `--judge-ensemble no-gemini` / `--judge claim-only`
- `API 404 ...v1/responses...` → `openai-detect` 대신 `openai-codex-detect`
- exploit 첫 실행 5~15분 docker build → `--keep-docker-images`로 정리 방지
- bench 옛 코드로 동작 → `uv tool install --force --editable .`
