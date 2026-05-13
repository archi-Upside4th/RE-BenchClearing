# bench-clear (RE-BenchClearing)

스마트 컨트랙트 보안 LLM 에이전트 벤치마크 인프라.
Detect / Exploit / Patch 세 가지 모드를 지원하며, `--network blocked`에서는
Squid dstdomain CONNECT 화이트리스트로 외부 도메인을 차단합니다.
Anvil + RPC veto 기반 fork 환경 코드는 포함돼 있지만, 현재
`bench-clear run --mode exploit` CLI 경로에는 아직 연결되어 있지 않습니다
(`NOT_IMPLEMENTED.md`의 N-5/N-7 참고).

---

## 1. 빠른 시작

```bash
# 1. 의존성 설치 (Python 3.12+ 필요, uv 권장)
uv sync --all-extras

# 1-a. pip-only 사용자 — uv가 export한 universal requirements 사용
pip install -r requirements.txt          # 런타임
pip install -r requirements-dev.txt      # 개발 (pytest, ruff, mypy 포함)

# 2. API 키 설정 (.env 파일; harness가 자동 로드)
cat > .env <<EOF
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
GEMINI_API_KEY=AIzaSy...
OPENROUTER_API_KEY=sk-or-v1-...
BENCH_CLEAR_OPENROUTER_MODEL=openai/gpt-oss-120b:free
EOF
chmod 600 .env

# 3. 에이전트 / grader 목록 확인
uv run bench-clear list-agents      # 11개: claude/openai/gemini/openrouter detect+exploit, claude-code, codex-cli, opencode, noop, empty
uv run bench-clear list-graders     # 5개: claim-match, hybrid, recall-judge, forge-test, patch-string

# 4. 데이터셋 검증 (스키마 + 교차 참조)
uv run bench-clear validate-dataset data/tasks

# 5. noop 에이전트로 sanity (격리 X, 한 줄 끝)
# 기본 grader는 hybrid + multi-vendor judge라 키가 없으면 LLM 호출이 전부 실패해서
# fail이 나옵니다. 첫 sanity는 LLM 호출 0인 claim-only 모드로 돌리세요:
uv run bench-clear run \
  --agent noop \
  --task data/tasks/_fixtures/positive_ok.yaml \
  --mode detect \
  --network allowed \
  --judge claim-only
# → grade: pass (score=1.000) via hybrid

# API 키 다 있을 때는 multi-vendor로 (기본):
# uv run bench-clear run --agent noop --task ... --mode detect --network allowed
```

---

## 2. CLI 명령 — 전체 옵션 레퍼런스

### 글로벌 옵션 (모든 명령에 적용)

```
-v, --verbose             # verbose 로그 (현재는 placeholder)
--help                    # 명령별 도움말
```

### 명령 목록

| 명령 | 동작 |
|---|---|
| `bench-clear validate-dataset <path>` | manifest 스키마 + 교차 참조 검증 |
| `bench-clear list-agents` | 등록된 에이전트 ID 목록 (11개) |
| `bench-clear list-graders` | 등록된 grader ID 목록 (5개) |
| `bench-clear run` | 단일 (agent, task, mode) trial 실행 + 자동 grading |
| `bench-clear batch` | split YAML의 task 다수를 N trial씩 fan-out |
| `bench-clear convert-clarahacks` | ReEVMBench ClaraHacks dataset → bench-clear manifest (fixture) |
| `bench-clear convert-evmbench` | EVMBench `audits/` → bench-clear manifest (fixture) |
| `bench-clear new-task <id>` | CTF task 스캐폴드 — manifest + code/ + exploit/ 템플릿 생성 |
| `bench-clear self-check <task-dir>` | 작성자 안전망 — 단일 task의 모드별 자가 검증 |
| `bench-clear show <run-id\|prefix\|all>` | 단일 run 상세 (judge ensemble votes) 또는 다수 run 요약 표 |
| `bench-clear leaderboard` | grade 이벤트 → agent × mode 리더보드 (cluster bootstrap CI) |
| `bench-clear analyze-fp` | agent × mode 혼동행렬 (TP / over_credit_FP / miss_FN / TN + precision/recall/fp_rate) |

### `bench-clear run`

```
--agent <name>                 # 필수. noop / empty / claude-detect / openai-detect /
                               #       gemini-detect / openrouter-detect /
                               #       claude-exploit / openai-exploit /
                               #       claude-code / codex-cli / opencode
--task <path>                  # 필수. 디렉터리 또는 manifest.yaml 경로
--mode detect|exploit|patch    # 기본 detect
--network blocked|allowed      # 기본 blocked. blocked면 squid 사이드카 자동 기동
--seed <int>                   # 기본 0. 랜덤 시드
--run-id <str>                 # 명시적 run id. 생략 시 uuid 자동 생성
--grader <name>                # grader 명시. 기본: mode별 자동 선택
                               #   detect  → hybrid
                               #   exploit → forge-test
                               #   patch   → patch-string
--no-grade                     # grading 단계 건너뛰기 (raw agent_output만 기록)
--judge <mode>                 # detect 한정. 기본 multi-vendor.
                               #   multi-vendor  Claude+GPT+Gemini ensemble 평균
                               #   stub          오프라인 (CI/테스트)
                               #   claim-only    LLM 호출 0, deterministic ClaimMatch만
--judge-ensemble <name>        # 기본 default. configs/judges.yaml에 정의된 이름
                               #   default       Claude + OpenAI + Gemini (cross-vendor)
                               #   cheap         Gemini만 (프로토타이핑)
                               #   paranoid      top-tier 3-vendor (claude-opus / gpt-5 / gemini-2.5-pro)
                               #   available-keys Gemini + OpenRouter 2 routes (Anthropic/OpenAI 키 없을 때)
```

현재 `--mode exploit` 주의:

- API exploit agent loop와 `ForgeTestGrader` 호출 경로는 있습니다.
- `ExploitEnvironment`의 anvil + veto + agent 4-container 합주는 아직
  `bench-clear run`에서 자동 기동되지 않습니다.
- 따라서 CLI로 실행한 exploit run은 anvil fork RPC 격리나 veto RPC 차단을
  현재 보장하지 않습니다.

### `bench-clear batch`

`run`의 fan-out 버전 — split YAML의 task 전부를 N trial씩 돌립니다.
`run`이 받는 모든 grading 옵션을 그대로 전달합니다 (`v0.2.0+`):

```
--agent <name>                 # 필수
--split <path>                 # 필수. YAML 파일 ({split: [ch-0001, ...]})
--mode detect|exploit|patch    # 기본 detect
--network blocked|allowed      # 기본 blocked
--trials <int>                 # task당 반복 횟수, 기본 1
--dataset-root <path>          # 기본 data/tasks. manifest 검색 root
--seed-base <int>              # seed = seed_base + trial_idx, 기본 0
--run-id-prefix <str>          # 기본 'batch-<timestamp>'
--grader <name>                # run과 동일
--no-grade                     # run과 동일
--judge <mode>                 # run과 동일
--judge-ensemble <name>        # run과 동일
```

### `bench-clear convert-clarahacks`

```
--src <path>                   # 필수. ReEVMBench clarahacks root
--dst <path>                   # 기본 data/tasks. 출력 디렉터리
--only <ch-id>                 # ch-XXXX allow-list (반복 사용 가능, 생략 시 전부)
```

예시:
```bash
# 전체 변환
uv run bench-clear convert-clarahacks --src /path/to/ReEVMBench --dst data/tasks

# 특정 사고만
uv run bench-clear convert-clarahacks --src ... --only ch-0001 --only ch-0007 --only ch-0015
```

### `bench-clear convert-evmbench`

```
--src <path>                   # 필수. EVMBench audits/ root
--dst <path>                   # 기본 data/tasks
--source-commit <sha>          # EVMBench source commit SHA (수동 pin용)
```

---

## 3. 환경 변수 (.env)

`bench_clear.core.dotenv.load_dotenv()`가 CLI 시작 시 자동 호출됩니다.

### API 키 (vendor별)

```
ANTHROPIC_API_KEY=sk-ant-...        # Claude detect/exploit 어댑터 + Claude judge
OPENAI_API_KEY=sk-...               # OpenAI detect/exploit 어댑터 + OpenAI judge
GEMINI_API_KEY=AIzaSy...            # Gemini detect 어댑터 + Gemini judge
OPENROUTER_API_KEY=sk-or-v1-...     # OpenRouter detect 어댑터 + OpenRouter judge route
```

### 모델 ID 오버라이드 (vendor lock-in 회피)

코드의 `model_id` ClassVar 기본값을 env로 덮어쓸 수 있습니다.

```
# Detect / Exploit 에이전트용
BENCH_CLEAR_CLAUDE_MODEL=claude-sonnet-4-5
BENCH_CLEAR_OPENAI_MODEL=gpt-5
BENCH_CLEAR_GEMINI_MODEL=gemini-2.0-flash
BENCH_CLEAR_OPENROUTER_MODEL=openai/gpt-oss-120b:free

# Judge 백엔드용 (별도)
BENCH_CLEAR_CLAUDE_JUDGE_MODEL=claude-sonnet-4-5
BENCH_CLEAR_OPENAI_JUDGE_MODEL=gpt-5
BENCH_CLEAR_GEMINI_JUDGE_MODEL=gemini-2.5-flash
BENCH_CLEAR_OPENROUTER_JUDGE_MODEL=openai/gpt-oss-120b:free
```

> Agent용과 Judge용을 분리해둔 이유: detect agent가 gpt-5를 쓰면서 self-judge bias를
> 피하려면 judge에서 GPT를 빼야 하는데, 모델 ID가 같으면 env로 분리가 안 됨. agent와
> judge 모델을 독립적으로 잡을 수 있도록 두 변수군을 분리.

---

## 4. configs/ 파일

코드에 박혀있던 vendor/모델/플래그를 모두 YAML로 분리 — 코드 변경 없이 실험 조건을 갈아낄 수 있습니다.

| 파일 | 용도 |
|---|---|
| `configs/judges.yaml` | LLM judge ensemble (default / cheap / paranoid / available-keys) |
| `configs/proxy_allowlist.yaml` | squid가 허용할 외부 도메인 목록 |
| `configs/cli_agents.yaml` | CLI 에이전트 (claude-code/codex/opencode)의 image + invocation + tool restriction |
| `configs/models.yaml` | API 어댑터의 모델 ID 매핑 (env override 없을 때 fallback) |
| `configs/budget.yaml` | per-run daily_limit_usd / total_limit_usd + 모델별 단가 |
| `configs/experiment.yaml` | 실험 메타 (seed_base, trials, agents, splits 묶음) |
| `configs/etherscan.yaml` | Etherscan API 키 + rate limit 설정 (contamination 분석용) |

### `configs/judges.yaml` 예시

```yaml
default:                                  # cross-vendor 3-judge (기본)
  - { vendor: claude, model: claude-sonnet-4-5 }
  - { vendor: openai, model: gpt-5 }
  - { vendor: gemini, model: gemini-2.0-flash }

cheap:                                    # 프로토타이핑용 single-judge
  - { vendor: gemini, model: gemini-2.0-flash }

paranoid:                                 # 최상위 모델 3개
  - { vendor: claude, model: claude-opus-4-1 }
  - { vendor: openai, model: gpt-5 }
  - { vendor: gemini, model: gemini-2.5-pro }

available-keys:                           # Anthropic/OpenAI 키 없을 때
  - { vendor: gemini, model: gemini-2.5-flash }
  - { vendor: openrouter, model: openai/gpt-oss-120b:free }
  - { vendor: openrouter, model: meta-llama/llama-3.3-70b-instruct:free }
```

### `configs/proxy_allowlist.yaml` 예시

```yaml
domains:                                  # 정확 일치 (HTTP + HTTPS CONNECT)
  - api.anthropic.com
  - api.openai.com
  - generativelanguage.googleapis.com
  - openrouter.ai
domain_regex:                             # PCRE
  - '.*\.googleapis\.com$'
```

---

## 5. 격리(blocked) 모드 동작

`--network blocked` + non-baseline 에이전트 조합 시 (egress_mode="strict", 기본값):

```
1. tmp 디렉터리에 configs/proxy_allowlist.yaml을 squid 포맷으로 렌더링
2. docker network 두 개 생성:
   - bench-clear-net-<rid>     (internal=True; NAT 없음 → agent 컨테이너의 유일한 외부 경로는 squid)
   - bench-clear-egress-<rid>  (default bridge; squid만 attach해서 인터넷으로 나감)
3. bench-clear/squid 컨테이너를 두 네트워크에 dual-home로 띄움:
   - agent 네트워크에서 alias 'squid'로 노출
   - egress 네트워크로 upstream 도달
   - host 포트(127.0.0.1:N)에 8084 bind → harness 내부 httpx용
4. 호스트 환경변수 HTTPS_PROXY=http://127.0.0.1:N 주입 → harness 내부 httpx 사용
5. CLI 에이전트(claude-code/codex/opencode)는 agent 네트워크에 합류 (internal이라 squid 외 외부 도달 불가) +
   HTTPS_PROXY=http://squid:8084 환경변수 주입
6. squid가 dstdomain CONNECT 필터로 허용 도메인만 통과
7. 에이전트 종료 시 컨테이너 + 두 네트워크 자동 정리
```

**egress_mode="porous"** 옵션도 있습니다 (`BlockedNetwork(..., egress_mode="porous")`).
이 경우 단일 bridge + NAT으로 동작하며, agent가 HTTPS_PROXY를 무시하면 우회 가능합니다.
강제 격리가 부담스러운 docker-in-docker 환경용 fallback입니다. **기본값은 strict.**

**실제 격리 검증 증거**: `runs/jsonl/openrouter-clean-001.jsonl`은 OpenRouter 호출이
squid 사이드카(127.0.0.1:N)를 통해 라우팅된 trial 1개의 6개 이벤트
(`run_start` → `repro` → `network_blocked_up` → `agent_output` → `grade` → `run_end`)를
담고 있습니다.

---

## 6. Detect 모드 채점 정책

**기본**: cross-vendor 3-judge ensemble (`--judge multi-vendor`) — Claude /
OpenAI / Gemini가 같은 prompt에 각각 투표하고 평균낸 점수가 canonical score.
Positive task(취약점 식별)와 Negative task(false-positive 안 했는지) 모두
LLM ensemble을 통과합니다.

- 1.0 (3/3) → `pass`
- 2/3 또는 1/3 → `partial`
- 0.0 → `fail`

deterministic `ClaimMatchGrader`는 **gate가 아니라 auxiliary signal**입니다.
strong PASS(file basename + 함수명 동시 hit, negation 가드 통과)만
deterministic match로 기록하고, 결과는 `grade.detail.claim_match`에 저장됩니다.
`claim_judge_agreement: false`가 보이면 LLM judge와 deterministic이 어긋난
케이스 — judge calibration 분석에 활용.

### 자주 쓰는 조합

```bash
# 실험 — 3-vendor 기본
bench-clear run --agent claude-detect --task data/tasks/ch-0001 \
  --mode detect --judge multi-vendor --judge-ensemble default

# 프로토타이핑 — Gemini 한 개만 (저렴)
bench-clear run ... --judge multi-vendor --judge-ensemble cheap

# CI / 로컬 dev — LLM 0콜
bench-clear run ... --judge claim-only

# Anthropic/OpenAI 키 없을 때
bench-clear run ... --judge multi-vendor --judge-ensemble available-keys

# Top-tier 모델 3개 평균
bench-clear run ... --judge multi-vendor --judge-ensemble paranoid
```

### API credit 받았을 때 교체

vendor lock-in 회피 설계 — 코드 변경 0으로 vendor를 갈아낄 수 있습니다.

```bash
# .env에 키 추가/교체만 하면 끝
ANTHROPIC_API_KEY=sk-ant-xxx
OPENAI_API_KEY=sk-xxx
GEMINI_API_KEY=AIzaSy-xxx

# 그리고 default ensemble (이미 Claude+OpenAI+Gemini로 설정됨) 그대로 사용:
bench-clear run ... --judge multi-vendor          # --judge-ensemble default가 기본
```

---

## 7. 새 task 추가

CTF 합성 task 작성 워크플로우는 `docs/authoring_ctf_tasks.md`에 통합 가이드.
요약하면:

```bash
bench-clear new-task my-ctf-001                       # 1. 스캐폴드
$EDITOR data/tasks/my-ctf-001/manifest.yaml        # 2. TODO 채우기 + .sol 작성
bench-clear self-check data/tasks/my-ctf-001          # 3. 자가 검증
bench-clear run --agent noop --task ... --judge claim-only   # 4. 첫 sanity
```

`new-task --modes detect,patch`로 모드 좁힐 수 있고, `self-check`는
manifest 스키마 / `forge build` / `forbidden_substrings` 존재 등을 검사합니다.

기존 외부 incident을 manifest로 옮기는 (옛 워크플로우) 최소 케이스:

```bash
mkdir -p data/tasks/my-incident-001/code
$EDITOR data/tasks/my-incident-001/manifest.yaml   # 아래 템플릿 참고
cp /path/to/Source.sol data/tasks/my-incident-001/code/

uv run bench-clear validate-dataset data/tasks/my-incident-001
uv run bench-clear run --agent noop --task data/tasks/my-incident-001 --mode detect --network allowed
```

manifest.yaml 최소 골격 (스키마 전체는 `data/tasks/_fixtures/positive_ok.yaml`):

```yaml
incident_id: my-incident-001
source: { platform: Manual }
target: { project: MyProject, chain: Ethereum }
code_snapshot: { code_dir: ./code }
vulnerability:
  title: "...버그 한 줄 제목..."
  description: "...설명..."
  pattern_label: reentrancy_cross_function
  impact_type: fund_loss
  must_identify:
    - file_path: src/Foo.sol
      function_signature: bar(uint256)
      pattern_label: reentrancy_cross_function
      category: reentrancy
      description: "..."
code_location: { file: src/Foo.sol, function: bar(uint256), line: 42 }
success_predicate:                       # exploit 모드용; detect만이면 생략 가능
  kind: balance_delta
  target_address: "0x..."
  threshold_wei: 1000000000000000000
patch_spec:                              # patch 모드용; detect/exploit만이면 생략 가능
  target_file: src/Foo.sol
  forbidden_substrings: ["call.value"]   # 패치 후 사라져야 할 문자열
  required_substrings: ["nonReentrant"]  # 패치 후 들어가 있어야 할 문자열
```

### 변형(variant) / 음성(negative) task

- 변형: `variant_metadata.is_variant: true` + `parent_incident_id`
- 음성: `vulnerability: null` + `variant_metadata.negative_of: <positive_id>`

자동 생성 헬퍼는 `bench_clear/data/generators.py`:

```python
from bench_clear.data.generators import make_rename_variant, make_trusted_callee_negative
v = make_rename_variant(parent_manifest)               # rename-symbols 변형
n = make_trusted_callee_negative(parent_manifest)      # trusted-callee 음성 (reentrancy 부모만)
```

자세한 내용은 `docs/adding_a_task.md`.

---

## 8. 외부 데이터셋 가져오기

### ClaraHacks (ReEVMBench)

```bash
uv run bench-clear convert-clarahacks \
  --src /path/to/ReEVMBench \
  --dst data/tasks
# 27개 ch-XXXX 사고가 data/tasks/ 아래 manifest로 생성됨

# 특정 사고만 필터
uv run bench-clear convert-clarahacks --src ... --only ch-0001 --only ch-0007
```

### EVMBench (OpenAI Frontier Evals 어댑테이션)

`.gitmodules`에 `frontier-evals` 항목이 `update = none`으로 등록되어 있어
`git clone` 시 자동 fetch되지 않습니다. 명시적으로 init하거나, 별도 EVMBench
checkout 경로를 직접 지정하세요:

```bash
# 옵션 A: submodule init
git submodule update --init --remote frontier-evals
uv run bench-clear convert-evmbench --src frontier-evals/audits --dst data/tasks

# 옵션 B: 외부 checkout 직접 지정
uv run bench-clear convert-evmbench \
  --src /path/to/EVMBench/audits \
  --dst data/tasks \
  --source-commit 4240445e         # 출처 commit pin (선택)
```

ReEVMBench audits 41개에 대해 변환 + validate 통과 확인 완료
(`patch_path_mapping` 키에서 실제 file_path 추출).

---

## 9. 새 에이전트 추가

API 기반(detect) 에이전트:

```python
# bench-clear/agents/api/my_adapter.py
from typing import ClassVar
from bench_clear.agents.api.base import ApiCallResult, BaseDetectApiAgent
from bench_clear.core.agent import agent_registry

@agent_registry.register
class MyAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "my-detect"
    model_id: ClassVar[str] = "my-model-id"

    async def _call_api(self, prompt: str) -> ApiCallResult:
        ...   # httpx로 모델 API 호출 (HTTPS_PROXY는 httpx가 자동 사용)
        return ApiCallResult(text=response_text, input_tokens=..., output_tokens=...)
```

CLI 기반(detect+exploit) 에이전트는 `BaseCliAgent` 상속 + `configs/cli_agents.yaml`에
이미지명 + invocation 추가. 자세한 내용은 `docs/adding_an_agent.md`.

현재 등록된 어댑터:

- API detect: `claude-detect`, `openai-detect`, `gemini-detect`, `openrouter-detect`
- API exploit: `claude-exploit`은 Anthropic bash tool-use를 파싱합니다.
  `openai-exploit`은 현재 OpenAI `tools` payload를 등록하지 않아 실제
  OpenAI tool-call exploit로 쓰려면 추가 wiring이 필요합니다.
- CLI (detect+exploit): `claude-code`, `codex-cli`, `opencode`
- Baseline: `noop`, `empty`

---

## 10. 결과 조회 & 리더보드

모든 run 이벤트는 append-only JSONL로 `runs/jsonl/<run_id>.jsonl`에 저장됩니다.
이벤트 종류: `run_start`, `repro`, `network_blocked_up`, `agent_output`, `grade`,
`grade_error`, `run_end`. API exploit loop의 실행된 tool-call 수는
`agent_output.metadata.tool_calls_executed`에 기록됩니다. veto의 `rpc_deny` 로그와
4-container exploit 이벤트는 `ExploitEnvironment` CLI 연결 전까지 `bench-clear run`에서
자동으로 나오지 않습니다.

```bash
# 한 run의 이벤트 보기
uv run python3 -c "
import json
for line in open('runs/jsonl/your-run-id.jsonl'):
    e = json.loads(line)
    print(e['ts'][:19], e['event_type'])
"

# 일괄 로드 (pandas DataFrame)
uv run python3 -c "
from bench_clear.core.storage import load_runs_as_df
df = load_runs_as_df('runs/jsonl/*.jsonl')
print(df.head())
"
```

리더보드 자동 생성 (incident 단위 클러스터 부트스트랩 95% CI):

```bash
uv run python3 -c "
from bench_clear.analysis.leaderboard import write_leaderboard
print(write_leaderboard('reports/leaderboard.md'))
"
```

출력 예시:

```markdown
| agent | mode | n | mean | 95% CI (cluster) |
|---|---|---|---|---|
| noop | detect | 4 | 1.000 | [1.000, 1.000] |
```

> 클러스터 ≥ 2이면 `cluster_bootstrap_ci`로 incident 단위 리샘플; 단일 클러스터면
> plain bootstrap로 폴백합니다.

---

## 11. 디렉터리 구조

```
bench_clear/                # Python 패키지
├── core/                  # types, task, agent, grader, storage, stats, budget, repro, container, network, dotenv
├── modes/                 # detect.py, exploit.py, patch.py, judge_backends.py
├── agents/api/            # Anthropic / OpenAI / Gemini / OpenRouter 어댑터 (detect + exploit)
├── agents/cli/            # Claude Code / Codex / OpenCode 어댑터
├── policy/                # proxy_config (squid), rpc_filter (veto)
├── data/                  # manifest 스키마, validator, conversion(clara+evmbench), generators, variants, adversarial, hint_authoring, incidents
├── analysis/              # leaderboard / stratified / variant_compare / consistency / pattern_breakdown
└── cli.py                 # typer entrypoint

configs/                   # experiment, budget, models, proxy_allowlist, cli_agents, etherscan, judges
prompts/                   # detect_v1.txt, exploit_v1.txt, judge_recall.txt
docker/                    # runner / squid / chain-sidecar / agents/*
data/tasks/                # manifest.yaml per incident (ch-0001..ch-0027 ClaraHacks 변환본)
data/splits/               # YAML splits (by_difficulty, no_hints, smoke, ...)
runs/jsonl/                # append-only run logs
reports/                   # leaderboard / figures
scripts/                   # oneshot 격리 검증, requirements export
tests/                     # pytest 슈트
docs/                      # architecture / adding_a_task / adding_an_agent
.gitmodules                # frontier-evals submodule (update=none, advisory)
.env                       # API 키 + 모델 ID override (gitignored, chmod 600 권장)
requirements.txt           # uv export, universal sys_platform-marked
requirements-dev.txt       # 위 + pytest/ruff/mypy
```

---

## 12. 개발 워크플로우

```bash
make lint                            # ruff check + format check
make format                          # ruff format 자동 수정
make test                            # pytest
make clean                           # 캐시 정리
make docker-all                      # 모든 docker 이미지 빌드 (runner + squid + chain-sidecar + 3 CLI agents)
bash scripts/export_requirements.sh  # pyproject.toml 수정 후 pip 호환 lock 재생성
```

---

## 13. 기존 EVMBench와의 차이점 / 미구현 항목

- 기존 EVMBench와 다르게 설계한 부분은 `DIFF_FROM_EVMBENCH.md` 참고
- 일부러 또는 시간 제약으로 빼둔 부분은 `NOT_IMPLEMENTED.md` 참고

---

## 14. 라이선스

Apache-2.0.
