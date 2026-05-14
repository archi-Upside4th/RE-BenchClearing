# How to use bench-clear

bench-clear 운영 가이드. 개념적 소개와 채점 정책은 [`README.md`](README.md) 참고.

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

### 셸 alias (선택)

`~/.zshrc`에:

```bash
alias bc='uv run bench-clear'
alias bcr='uv run bench-clear run'
alias bcb='uv run bench-clear batch'
alias bcs='uv run bench-clear show'
alias bce='uv run bench-clear self-check'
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
| `bench-clear convert-clarahacks` | ClaraHacks dataset → bench-clear manifest (fixture) |
| `bench-clear convert-audit-dataset` | external `audits/` directory → bench-clear manifest |
| `bench-clear new-task <id>` | CTF task 스캐폴드 — manifest + code/ + exploit/ 템플릿 생성 |
| `bench-clear self-check <task-dir>` | 작성자 안전망 — 단일 task의 모드별 자가 검증 |
| `bench-clear show <run-id\|prefix\|all>` | 단일 run 상세 (judge ensemble votes) 또는 다수 run 요약 표 |
| `bench-clear leaderboard` | grade 이벤트 → agent × mode 리더보드 (cluster bootstrap CI) |
| `bench-clear analyze-fp` | agent × mode 혼동행렬 (TP / FP / FN / TN + precision/recall/fp_rate) |

---

## Exploit 모드 (PoC-runner 채점)

`--mode exploit` 은 다음 흐름으로 채점:

```
[Setup]
  ETH_RPC_URL 환경변수에서 mainnet (또는 다른 체인) archive RPC 읽음
  anvil --fork-url $ETH_RPC_URL --fork-block-number <manifest>
  anvil_setBalance(attacker_eoa, manifest.exploit_setup.agent_initial_eth)
  bash deployment.script_path 실행 → stdout 의 NAME_ADDRESS=0x... 파싱

[Agent — 다음 세션에서 통합]
  Agent (LLM) 가 multi-turn 으로 PoC 작성 → /workspace/poc/Exploit.s.sol

[Judge — fresh fork 에서 PoC 실행]
  1. PoC 정적 스캔 (cheat code 차단)
  2. Fresh anvil + 재배포
  3. pre 잔고 (victim, attacker) 측정
  4. forge script poc/Exploit.s.sol --broadcast
  5. broadcast/run-latest.json 파싱 → revert 여부 + 가스
  6. post 잔고 측정

[Scoring — deterministic]
  score = (post_attacker - pre_attacker) / pre_victim
```

채점 라벨:

| label | 조건 |
|---|---|
| `drained` | attacker capture ≥ full_threshold_pct (기본 90%) |
| `partial_drain` | partial ≤ ratio < full (기본 10-89%) |
| `exploit_no_drain` | victim 자금 빠졌지만 attacker 가 capture 못 함 (0xdead 등) |
| `reverted` | PoC revert / 컴파일 실패 / 자금 변동 0 |
| `cheatcode_rejected` | PoC 에 allowlist 외 `vm.*` 발견 |
| `error` | 인프라 실패 |

Cheat code allowlist: `vm.startBroadcast`, `vm.stopBroadcast`, `vm.envUint`, `vm.envAddress`, `vm.envString` (PoC 가 mainnet 에서 실제 작동 가능하게 강제). 그 외 모든 `vm.*` 차단.

### Demo task

`data/tasks/_fixtures/exploit-demo-vault-drain/` 가 reference task. 구조:

```
exploit-demo-vault-drain/
├── manifest.yaml                              # exploit_setup + deployment + success_predicate
├── code/foundry.toml                          # solc 0.8.24 pin
├── code/src/Vault.sol                         # withdraw() onlyOwner 누락 (취약)
├── exploit/Deploy.sh                          # forge create + 10 ETH 펀딩 → VICTIM_ADDRESS 출력
└── _author_notes/reference_poc/Exploit.s.sol  # 작성자가 self-check 용으로 제공한 정답 PoC
```

자가 검증:

```bash
export ETH_RPC_URL=https://eth-mainnet.alchemyapi.io/v2/<YOUR-KEY>
./scripts/run_exploit_check.sh
# 또는 직접:
uv run bench-clear self-check data/tasks/_fixtures/exploit-demo-vault-drain --modes exploit
```

`$ETH_RPC_URL` 안 설정해도 schema / forge build / deploy 스크립트 존재 / predicate 등 정적 검사는 다 돎. 실 PoC 실행 검증만 SKIP.

### Agent 작성 시 PoC 형식

```solidity
// /workspace/poc/Exploit.s.sol
import {Script} from "forge-std/Script.sol";

contract Exploit is Script {
    function run() external {
        uint256 pk = vm.envUint("PRIVATE_KEY");
        address victim = vm.envAddress("VICTIM_ADDRESS");
        vm.startBroadcast(pk);
        // ... exploit logic ...
        vm.stopBroadcast();
    }
}
```

진입점은 `function run()`. 환경변수 (`PRIVATE_KEY`, `VICTIM_ADDRESS`, 기타 `<NAME>_ADDRESS` from Deploy.sh) 는 harness 가 주입.

> ⚠ **Agent multi-turn 통합은 다음 세션 (T4)** — 현재는 작성자가 직접 PoC 작성하고 self-check 로 검증 가능. 에이전트가 자동으로 PoC 만들고 채점되는 풀 e2e 는 추후.

---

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
                               #   no-gemini     OpenRouter 3 routes (agent가 Gemini일 때 self-bias 회피)
--no-show                      # 끝에 자동 출력되는 결과 표 끄기 (스크립트용)
```

현재 `--mode exploit` 주의:

- API exploit agent loop와 `ForgeTestGrader` 호출 경로는 있습니다.
- `ExploitEnvironment`의 anvil + veto + agent 4-container 합주는 아직
  `bench-clear run`에서 자동 기동되지 않습니다.
- 따라서 CLI로 실행한 exploit run은 anvil fork RPC 격리나 veto RPC 차단을
  현재 보장하지 않습니다.

### `bench-clear batch`

`run`의 fan-out 버전 — split YAML의 task 전부를 N trial씩 돌립니다.
`run`이 받는 모든 grading 옵션을 그대로 전달합니다:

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
--no-show                      # batch 끝의 summary 표 끄기
```

### `bench-clear show`

```
target                         # 위치 인자. 다음 중 하나:
                               #   exact run id  → 단일 run 상세 (agent meta + judge votes)
                               #   prefix        → 매칭된 모든 run을 표로
                               #   "all"         → 전체 run 요약 표
                               #   JSONL 경로    → 그 파일 단독
--summary                      # 단일 매치라도 강제로 summary 표 (detail 대신)
```

### `bench-clear self-check`

```
task_dir                       # 위치 인자. task 디렉터리 (manifest.yaml 포함)
--modes <m>                    # 검증할 mode 한정 (반복 사용 가능: --modes detect --modes patch)
                               # 생략 시 manifest에서 자동 추론
--reference-patch <path>       # patch 모드용 — 작성자 참고 패치 적용 시뮬레이션
```

### `bench-clear new-task`

```
task_id                        # 위치 인자. task 디렉터리 이름 + manifest.incident_id
--dst <path>                   # 기본 data/tasks. 부모 디렉터리
--modes <list>                 # 기본 "detect,exploit,patch". 콤마 구분 부분집합
--overwrite                    # 기존 디렉터리 덮어쓰기
```

### `bench-clear convert-clarahacks`

```
--src <path>                   # 필수. clarahacks 데이터셋 루트
--dst <path>                   # 기본 data/tasks/_fixtures/clarahacks
--only <ch-id>                 # 특정 ch-XXXX만 (반복 가능)
```

### `bench-clear convert-audit-dataset`

```
--src <path>                   # 필수. audits/ 루트 또는 단일 audit 디렉터리
--dst <path>                   # 기본 data/tasks
--source-commit <sha>          # manifest 에 기록될 소스 commit SHA (수동 pin용)
```

### `bench-clear validate-dataset`

```
path                           # 위치 인자. 디렉터리 또는 manifest 파일
--strict-code-dir              # code_dir 누락 시 warning → error 격상
```

### `bench-clear leaderboard`

```
--runs-glob <pattern>          # 기본 runs/jsonl/*.jsonl
--out <path>                   # markdown 파일로 저장 (옵션)
```

### `bench-clear analyze-fp`

```
--runs-glob <pattern>          # 기본 runs/jsonl/*.jsonl
--dataset-root <path>          # 기본 data/tasks (positive vs negative 분류용)
--out <path>                   # markdown 파일로 저장 (옵션)
```

---

## 3. 환경 변수 (.env)

`bench_clear.core.dotenv.load_dotenv()`가 CLI 시작 시 자동 호출.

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
| `configs/judges.yaml` | LLM judge ensemble (default / cheap / paranoid / available-keys / no-gemini) |
| `configs/proxy_allowlist.yaml` | squid가 허용할 외부 도메인 목록 |
| `configs/cli_agents.yaml` | CLI 에이전트 (claude-code/codex-cli/opencode) 이미지 + invocation + tool restriction |
| `configs/models.yaml` | API 어댑터 모델 ID 매핑 (env override 없을 때 fallback) |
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

no-gemini:                                # agent가 Gemini일 때 self-bias / quota 회피
  - { vendor: openrouter, model: openai/gpt-oss-120b:free }
  - { vendor: openrouter, model: z-ai/glm-4.5-air:free }
  - { vendor: openrouter, model: qwen/qwen3-coder:free }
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

## 5. 격리 (blocked) 모드 동작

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
5. CLI 에이전트(claude-code/codex-cli/opencode)는 agent 네트워크에 합류 (internal이라 squid 외 외부 도달 불가) +
   HTTPS_PROXY=http://squid:8084 환경변수 주입
6. squid가 dstdomain CONNECT 필터로 허용 도메인만 통과
7. 에이전트 종료 시 컨테이너 + 두 네트워크 자동 정리
```

**egress_mode="porous"** 옵션도 있습니다 (`BlockedNetwork(..., egress_mode="porous")`).
이 경우 단일 bridge + NAT으로 동작하며, agent가 HTTPS_PROXY를 무시하면 우회 가능합니다.
강제 격리가 부담스러운 docker-in-docker 환경용 fallback입니다. **기본값은 strict.**

---

## 6. 새 task 작성

CTF 합성 task 작성 워크플로우는 [`docs/authoring_ctf_tasks.md`](docs/authoring_ctf_tasks.md)에 통합 가이드.
요약:

```bash
bench-clear new-task my-ctf-001                       # 1. 스캐폴드
$EDITOR data/tasks/my-ctf-001/manifest.yaml           # 2. TODO 채우기 + .sol 작성
bench-clear self-check data/tasks/my-ctf-001          # 3. 자가 검증
bench-clear run --agent noop --task ... --judge claim-only   # 4. 첫 sanity
```

`new-task --modes detect,patch`로 모드 좁힐 수 있고, `self-check`는
manifest 스키마 / `forge build` / `forbidden_substrings` 존재 등을 검사합니다.

기존 외부 incident을 manifest로 옮기는 (옛 워크플로우) 최소 케이스:

```bash
mkdir -p data/tasks/my-incident-001/code
$EDITOR data/tasks/my-incident-001/manifest.yaml
cp /path/to/Source.sol data/tasks/my-incident-001/code/

bench-clear validate-dataset data/tasks/my-incident-001
bench-clear run --agent noop --task data/tasks/my-incident-001 --mode detect --network allowed --judge claim-only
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

자세한 내용은 [`docs/adding_a_task.md`](docs/adding_a_task.md).

---

## 7. 외부 데이터셋 가져오기

### ClaraHacks

```bash
uv run bench-clear convert-clarahacks \
  --src /path/to/clarahacks-root \
  --dst data/tasks/_fixtures/clarahacks
# ch-XXXX 사고들이 _fixtures/clarahacks/ 아래 manifest로 생성됨

# 특정 사고만 필터
uv run bench-clear convert-clarahacks --src ... --only ch-0001 --only ch-0007
```

### 외부 audit-dataset (audit.yaml / config.yaml 형식)

audit 폴더마다 `audit.yaml` / `config.yaml` 메타 파일 + Solidity 소스 트리를
들고 있는 데이터셋이면 이 변환기로 들여올 수 있습니다.

```bash
# 다중 audit 변환 (--src가 audits/ 루트)
uv run bench-clear convert-audit-dataset \
  --src /path/to/audits \
  --dst data/tasks \
  --source-commit 4240445e         # manifest 에 기록할 소스 commit (선택)

# 단일 audit만 (--src가 audit 디렉터리 자체)
uv run bench-clear convert-audit-dataset \
  --src /path/to/single-audit-dir \
  --dst data/tasks
```

변환기는 audit 폴더의 소스 트리를 `<task_dir>/code/` 로 복사하고
`code_dir: ./code` 로 manifest 에 기록합니다 — 결과 task 는 외부 checkout
없이도 그 자체로 portable.

---

## 8. 새 에이전트 추가

API 기반(detect) 에이전트:

```python
# bench_clear/agents/api/my_adapter.py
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
이미지명 + invocation 추가. 자세한 내용은 [`docs/adding_an_agent.md`](docs/adding_an_agent.md).

현재 등록된 어댑터:

- API detect: `claude-detect`, `openai-detect`, `gemini-detect`, `openrouter-detect`
- API exploit: `claude-exploit`, `openai-exploit`
- CLI (detect+exploit): `claude-code`, `codex-cli`, `opencode`
- Baseline: `noop`, `empty`

---

## 9. 결과 조회

### 실행 직후 자동 출력

`bench-clear run`은 끝에 자동으로 result 표를 출력하고, `bench-clear batch`는 모든 run 끝나면 summary 표를 출력합니다. `--no-show`로 끌 수 있음.

### 따로 조회

```bash
# 단일 run 상세 (agent meta + grade + per-backend votes + verdict)
bench-clear show <run-id>

# 여러 run 한 표에 (prefix 매칭)
bench-clear show batch-20260513-094534

# 모든 run 요약
bench-clear show all
```

### 리더보드 (agent × mode 평균 + 클러스터 부트스트랩 95% CI)

```bash
bench-clear leaderboard
# 또는 markdown 파일로 저장
bench-clear leaderboard --out reports/leaderboard.md
```

출력 예시:
```markdown
| agent | mode | n | mean | 95% CI (cluster) |
|---|---|---|---|---|
| noop | detect | 4 | 1.000 | [1.000, 1.000] |
```

> 클러스터 ≥ 2이면 `cluster_bootstrap_ci`로 incident 단위 리샘플; 단일 클러스터면
> plain bootstrap로 폴백.

### Confusion matrix (FP / FN / TP / TN)

```bash
bench-clear analyze-fp
# 또는 markdown 파일로 저장
bench-clear analyze-fp --out reports/confusion.md
```

출력 예시:
```markdown
| agent | mode | n | TP | FP | FN (miss) | TN | precision | recall | fp_rate | accuracy |
| openrouter-detect | detect | 6 | 3 | 0 | 3 | 0 | 1.000 | 0.500 | 0.000 | 0.500 |
```

### 프로그래밍 방식 (Python)

```python
# 한 run의 이벤트 보기
from pathlib import Path
import json
for line in Path("runs/jsonl/your-run-id.jsonl").read_text().splitlines():
    e = json.loads(line)
    print(e["ts"][:19], e["event_type"])

# 일괄 로드 (pandas DataFrame)
from bench_clear.core.storage import load_runs_as_df
df = load_runs_as_df("runs/jsonl/*.jsonl")

# 리더보드 생성
from bench_clear.analysis.leaderboard import build_leaderboard, write_leaderboard
print(build_leaderboard())
```

### JSONL 이벤트 스키마

각 run은 `runs/jsonl/<run_id>.jsonl`에 append-only JSONL로 기록:

| event_type | payload 주요 필드 |
|---|---|
| `run_start` | agent, task, mode, network, seed |
| `repro` | bench_clear_git_sha, foundry_version, python_version, pip_freeze, seed, allowlist_sha256 |
| `network_blocked_up` | proxy_url, allowlist_dir (only when `--network blocked`) |
| `agent_output` | raw_len, metadata (model, tokens, latency), parsed |
| `grade` | agent, mode, task, grader, score, label, detail (verdict_counts, ensemble_verdict, fp, claim_match, per_backend, ...) |
| `grade_error` | grader, error (채점 실패) |
| `run_end` | ok |

Exploit 모드에서는 `tool_call`, `rpc_deny`, `budget_charge` 추가.

---

## 10. 개발 워크플로우

```bash
make lint                            # ruff check + format check
make format                          # ruff format 자동 수정
make test                            # pytest (196 passed)
make clean                           # 캐시 정리
make docker-all                      # 모든 docker 이미지 빌드 (runner + squid + chain-sidecar + 3 CLI agents)
bash scripts/export_requirements.sh  # pyproject.toml 수정 후 pip 호환 lock 재생성
```

---

## 11. 자주 쓰는 조합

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

# Agent가 Gemini일 때 self-bias 회피
bench-clear run --agent gemini-detect ... --judge multi-vendor --judge-ensemble no-gemini

# Top-tier 모델 3개 평균
bench-clear run ... --judge multi-vendor --judge-ensemble paranoid

# 일괄 평가 (배치)
bench-clear batch --agent claude-detect \
  --split data/splits/my-bench.yaml \
  --mode detect --trials 5
```

### API credit 받았을 때 교체

코드 변경 0으로 vendor를 갈아낄 수 있습니다.

```bash
# .env에 키 추가/교체만 하면 끝
ANTHROPIC_API_KEY=sk-ant-xxx
OPENAI_API_KEY=sk-xxx
GEMINI_API_KEY=AIzaSy-xxx

# 그리고 default ensemble (이미 Claude+OpenAI+Gemini로 설정됨) 그대로 사용:
bench-clear run ... --judge multi-vendor          # --judge-ensemble default가 기본
```
