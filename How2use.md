# bench-clear — how to use

CLI 사용법만. 개념·설계는 [`README.md`](README.md).

---

## 설치 + 첫 실행

```bash
uv sync --all-extras                         # 의존성 (Python 3.12+)
uv tool install --editable .                 # 글로벌 `bench` 설치 (editable: 소스 수정 즉시 반영)
cp .env.example .env && vi .env              # API 키 채우기

bench list-agents                            # 에이전트 목록
bench list-graders                           # grader 목록

# 가장 짧은 명령
bench run --agent openrouter-detect --task data/tasks/_fixtures/positive_ok.yaml
```

> 글로벌 설치 안 하면 `uv run bench …`로 prefix.

---

## CLI 명령

| 명령 | 시그니처 | 용도 |
|---|---|---|
| `run` | `--agent X --task Y [...]` | 단일 (agent, task) 실행 + 채점 |
| `batch` | `--agents A,B --tasks T1,T2` | 여러 조합 sweep |
| `show` | `<run-id|prefix|all> [--report]` | 단일/다중 run 결과 표 |
| `diff` | `<a> <b>` | 두 run side-by-side 비교 |
| `stats` | `[--by agent,model] [--metric ...]` | runs/summary.csv 그룹별 평균 |
| `leaderboard` | `[--out path]` | agent×mode 집계 (Markdown) |
| `export-leaderboard` | `--out public/data` | 프론트엔드용 JSON |
| `analyze-fp` | `[--dataset-root path]` | TP/FP/FN/TN confusion matrix |
| `validate-dataset` | `<path>` | manifest schema + cross-ref 검사 |
| `new-task` | `<task-id> [--modes detect,exploit]` | task 스캐폴드 |
| `self-check` | `<task-dir>` | task 작성자용 sanity check |
| `convert-clarahacks` | `--src <path> [--only ch-NNNN]` | ClaraHacks → 우리 형식 |
| `convert-audit-dataset` | `--src <path>` | 외부 audit 데이터셋 → 우리 형식 |
| `build-cli-images` | `[--agent codex-cli|claude-code|all]` | CLI agent 도커 이미지 빌드 |
| `cleanup` | `[--dry-run]` | docker 좀비 + 캐시 정리 |

각 명령 `--help`로 옵션 전체 확인 가능.

---

## `run` 옵션

**필수**

| 옵션 | 설명 |
|---|---|
| `--agent` | `list-agents`에 있는 이름 (e.g. `openrouter-detect`, `claude-exploit`, `codex-cli`) |
| `--task` | task 디렉토리 또는 manifest.yaml 경로 |

**자주 쓰는 옵션** (다 default 있음)

| 옵션 | default | 설명 |
|---|---|---|
| `--mode` | `detect` | `detect` / `exploit` |
| `--network` | `blocked` | `blocked` (squid proxy + allowlist) / `allowed` (격리 해제) |
| `--judge-ensemble` | `default` | `configs/judges.yaml`의 ensemble 이름. 무료 키만 있으면 `no-gemini` |
| `--judge` | `multi-vendor` | `multi-vendor` / `stub` / `claim-only` |
| `--grader` | mode 자동 | detect=`recall-judge` / exploit=`poc-runner` |
| `--no-grade` | `False` | 채점 스킵 (run만) |
| `--keep-docker-images` | `False` | exploit 모드 이미지 보존 (디스크 +3GB, 재실행 빠름) |
| `--no-show` | (있으면 켜짐) | 끝나면 결과 표 출력 안 함 |

잘못된 값은 typer가 거부 (`Invalid value for '--network': 'allow' is not one of ...`).

---

## CLI agent (`codex-cli`, `claude-code`) 사용 전

```bash
bench build-cli-images --agent codex-cli     # 도커 이미지 빌드 (한 번만, ~5분)
bench build-cli-images --agent claude-code   # 또는
bench build-cli-images                        # 전부
```

CLI agent로 detect 실행:

```bash
bench run --agent codex-cli --task <T> --mode detect --judge-ensemble no-gemini
```

---

## 환경 변수 (`.env`)

| 변수 | 용도 |
|---|---|
| `ANTHROPIC_API_KEY` | claude-detect / claude-exploit / claude-code / claude judge |
| `CLAUDE_CODE_OAUTH_TOKEN` | Claude Code 에이전트 + Claude judge backend 둘 다 사용. `claude setup-token` 으로 발급한 장수명 OAuth 토큰. Pro/Max 구독 quota 로 동작 (judge 도 API key 결제 없이 굴러감). `ANTHROPIC_API_KEY` 와 둘 다 있으면 OAuth 우선. |
| `OPENAI_API_KEY` | openai-detect / openai-exploit / openai-codex-detect / codex-cli / openai judge |
| `GEMINI_API_KEY` | gemini-detect / gemini-exploit / gemini judge |
| `OPENROUTER_API_KEY` | openrouter-detect / openrouter-exploit / openrouter judge |
| `BENCH_CLEAR_OPENROUTER_MODEL` | OpenRouter 기본 모델 override |
| `BENCH_CLEAR_OPENAI_MODEL` | OpenAI 기본 모델 override (e.g. `gpt-5.5`, `gpt-5-codex`) |
| `CODEX_MODEL` | codex-cli 도구가 호출할 모델 |
| `BENCH_CLEAR_EGRESS_MODE` | `strict` (기본) / `porous` (Docker Desktop fallback) |
| `BENCH_CLEAR_SQUID_WAIT_S` | squid 부팅 대기 (기본 30초) |
| `ETH_RPC_URL` | exploit 모드 — mainnet archive RPC (Alchemy/Infura) |
| `ETHERSCAN_API_KEY` | exploit agent가 verified source fetch 시 사용 |

---

## 자주 쓰는 패턴

```bash
# detect — 무료 모델 + 무료 judge ensemble
bench run --agent openrouter-detect --task <T> --judge-ensemble no-gemini

# detect — OpenAI codex 모델 (Responses API 직접)
bench run --agent openai-codex-detect --task <T> --judge-ensemble no-gemini

# exploit — 무료 모델
bench run --agent openrouter-exploit --task <T> --mode exploit

# 다른 모델 한 번만 시도
BENCH_CLEAR_OPENROUTER_MODEL=anthropic/claude-haiku-4.5 \
  bench run --agent openrouter-exploit --task <T> --mode exploit

# 결과 확인
bench show <run-id>                          # 단일 run 표
bench show <run-id> --report                 # 표 + agent 리포트 본문
bench show all                               # 전체 run 요약 표
bench diff <a> <b>                           # 두 run 비교

# 누적 집계 (runs/summary.csv 자동 누적)
bench stats                                  # agent × model 평균
bench stats --by task                        # task별 평균
bench stats --metric score,latency_s         # 특정 metric만
bench stats --format csv > avg.csv           # CSV로 export

# 리더보드
bench leaderboard                            # Markdown stdout
bench leaderboard --out leaderboard.md       # 파일로
bench export-leaderboard --out public/data   # 프론트엔드용 JSON
```

---

## 결과 위치

| 항목 | 위치 |
|---|---|
| 이벤트 로그 | `runs/jsonl/<run-id>.jsonl` |
| Agent 리포트 (markdown) | `runs/reports/<run-id>__<task>__<agent>__<mode>.md` |
| 작성된 PoC (exploit 모드) | `runs/pocs/<run-id>__<task>__<agent>__exploit.sol` |
| Judge cache (재사용) | `runs/judge_cache/` |
| Run 한 줄 요약 (auto-append) | `runs/summary.csv`, `runs/summary.jsonl` |

---

## 트러블슈팅

- `docker daemon not running` → Docker Desktop / OrbStack 시작 후 재실행
- `squid did not become reachable on ...` → 콜드 스타트 timing. `BENCH_CLEAR_SQUID_WAIT_S=60`으로 늘리거나 OrbStack/Colima/Linux native Docker 사용 권장 (Docker Desktop은 strict 모드와 호환성 이슈)
- `judge ensemble 'X' resolved to zero backends` → `.env`에 해당 vendor 키가 있는지 확인, 또는 `--judge-ensemble no-gemini`
- `(API 404: ...only supported in v1/responses...)` → gpt-5-codex처럼 Responses-only 모델은 `openai-detect` 대신 `openai-codex-detect` 사용
- exploit 모드 첫 실행 시 5~15분 docker build (이후 cached, ~5분)
- bench 명령이 옛 코드로 동작하는 듯 → `uv tool install --force --editable .`로 재설치
