# bench-clear — how to use

CLI 사용법만. 개념·설계는 [`README.md`](README.md).

---

## 설치 + 첫 실행

```bash
uv sync --all-extras                         # 의존성 (Python 3.12+)
uv tool install .                            # 글로벌 `bench` / `bench-clear` 설치 (한 번만)
cp .env.example .env && vi .env              # API 키 + 모델 ID 채우기

bench list-agents                            # 에이전트 / grader 목록 확인
bench list-graders

# 가장 짧은 명령 — 필수 옵션 2개만
bench run \
  --agent openrouter-detect \
  --task data/tasks/_fixtures/positive_ok.yaml
```

> 글로벌 설치 안 한다면 모든 명령을 `uv run bench …` 또는 `uv run bench-clear …`로 prefix.
> 코드 수정을 즉시 반영하려면 `uv tool install --editable .` (editable mode), 수정 후 재설치는 `uv tool install --force .`.

---

## CLI 명령 한눈에

| 명령 | 용도 |
|---|---|
| `run --agent X --task Y` | 단일 (agent, task) 실행 + 채점 |
| `batch --agents A,B --tasks T1,T2` | 여러 조합 sweep |
| `show <run-id> [--report]` | 단일 run 결과 표 / agent 리포트 출력 |
| `show all` | 전체 run 요약 표 |
| `diff <a> <b>` | 두 run side-by-side 비교 |
| `leaderboard` | agent×mode 집계 (Markdown) |
| `export-leaderboard --out public/data` | 프론트엔드용 JSON 출력 |
| `validate-dataset <path>` | manifest schema + cross-ref 검사 |
| `new-task --task-id X` | task 스캐폴드 |
| `convert-clarahacks --src ...` | 외부 데이터셋 → bench-clear 형식 |
| `cleanup` | docker 좀비 + 캐시 정리 |

각 명령 `--help`로 옵션 전체 확인 가능.

---

## `run` 옵션

**필수**

| 옵션 | 설명 |
|---|---|
| `--agent` | `list-agents`에 있는 이름 (e.g. `openrouter-detect`, `claude-exploit`) |
| `--task` | task 디렉토리 또는 manifest.yaml 경로 |

**자주 쓰는 옵션** (다 default 있음)

| 옵션 | default | 설명 |
|---|---|---|
| `--mode` | `detect` | `detect` / `exploit` / `patch` |
| `--network` | `blocked` | `blocked` (squid proxy) / `allowed` (격리 해제) |
| `--judge-ensemble` | `default` | `configs/judges.yaml`의 ensemble 이름. 무료 키만 있으면 `no-gemini` |
| `--judge` | `multi-vendor` | `multi-vendor` / `stub` / `claim-only` |
| `--grader` | mode 자동 | detect=`recall-judge` / exploit=`poc-runner` / patch=`patch-string` |
| `--no-grade` | `False` | 채점 스킵 (run만) |
| `--keep-docker-images` | `False` | exploit 모드 이미지 보존 (디스크 +3GB, 재실행 빠름) |
| `--show` / `--no-show` | `True` | 끝나면 결과 표 출력 |

잘못된 값은 typer가 거부 (`Invalid value for '--network': 'allow' is not one of 'blocked', 'allowed'`).

---

## 환경 변수 (`.env`)

| 변수 | 용도 |
|---|---|
| `ANTHROPIC_API_KEY` | claude-detect / claude-exploit / claude judge |
| `OPENAI_API_KEY` | openai-detect / openai-exploit / openai judge |
| `GEMINI_API_KEY` | gemini-detect / gemini judge |
| `OPENROUTER_API_KEY` | openrouter-detect / openrouter-exploit / openrouter judge |
| `BENCH_CLEAR_OPENROUTER_MODEL` | OpenRouter 기본 모델 override |
| `BENCH_CLEAR_*_JUDGE_MODEL` | judge별 모델 override |
| `ETH_RPC_URL` | exploit 모드 — mainnet archive RPC (Alchemy/Infura) |
| `ETHERSCAN_API_KEY` | exploit agent가 verified source fetch 시 사용 |

---

## 자주 쓰는 패턴

```bash
# detect — 무료 모델 + 무료 judge ensemble
uv run bench-clear run --agent openrouter-detect --task <T> --judge-ensemble no-gemini

# exploit — 무료 모델
uv run bench-clear run --agent openrouter-exploit --task <T> --mode exploit

# 다른 모델 한 번만 시도
BENCH_CLEAR_OPENROUTER_MODEL=anthropic/claude-haiku-4.5 \
  uv run bench-clear run --agent openrouter-exploit --task <T> --mode exploit

# 결과 확인
uv run bench-clear show <run-id>             # 표
uv run bench-clear show <run-id> --report    # 표 + agent 리포트 본문
uv run bench-clear diff <a> <b>              # 두 run 비교

# 리더보드 (정적 프론트엔드용 JSON)
uv run bench-clear export-leaderboard --out public/data
```

---

## 결과 위치

| 항목 | 위치 |
|---|---|
| 이벤트 로그 | `runs/jsonl/<run-id>.jsonl` |
| Agent 리포트 (markdown) | `runs/reports/<run-id>__<task>__<agent>__<mode>.md` |
| 작성된 PoC (exploit 모드) | `runs/pocs/<run-id>__<task>__<agent>__exploit.sol` |
| Judge cache (재사용) | `runs/judge_cache/` |

---

## 트러블슈팅

- `docker daemon not running` → Docker Desktop 시작 후 재실행
- `judge ensemble 'X' resolved to zero backends` → `.env`에 해당 vendor 키가 있는지 확인, 또는 `--judge-ensemble no-gemini` 사용
- exploit 모드 첫 실행 시 5~15분 docker build (이후 cached, ~5분)
- agent가 hang하는 듯하면 → 240초 hard deadline 자동 발동, 정리는 다음 run의 defensive sweep이 처리
