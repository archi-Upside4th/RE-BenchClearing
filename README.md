# secbench (RE-BenchClearing)

스마트 컨트랙트 보안 LLM 에이전트 벤치마크 인프라.
Detect / Exploit / Patch 세 가지 모드를 지원하며, Squid SNI 화이트리스트로
외부 도메인을 차단하고 Anvil + RPC veto 사이드카로 체인 fork 환경을 제공합니다.

---

## 1. 빠른 시작

```bash
# 1. 의존성 설치 (Python 3.12+ 필요, uv 권장)
uv sync --all-extras

# 2. API 키 설정 (.env 파일)
cat > .env <<EOF
GEMINI_API_KEY=AIzaSy...your_key...
SECBENCH_GEMINI_MODEL=gemini-2.0-flash
EOF
chmod 600 .env

# 3. 에이전트 / grader / skill 목록 확인
uv run secbench list-agents
uv run secbench list-graders
uv run secbench list-skills

# 4. 데이터셋 검증 (스키마 + gold pass 확인)
uv run secbench validate-dataset data/tasks/_fixtures

# 5. noop 에이전트로 sanity (격리 X, 한 줄 끝)
uv run secbench run \
  --agent noop \
  --task data/tasks/_fixtures/positive_ok.yaml \
  --mode detect \
  --network allowed
```

---

## 2. CLI 명령

| 명령 | 동작 |
|---|---|
| `secbench validate-dataset <path>` | manifest 스키마 + 교차 참조 + gold pass 검증 |
| `secbench list-agents` | 등록된 에이전트 ID 목록 |
| `secbench list-graders` | 등록된 grader ID 목록 |
| `secbench list-skills` | `skills/` 폴더의 SKILL.md 목록 |
| `secbench run` | 단일 (agent, task, mode) trial 실행 |

### `secbench run` 옵션

```
--agent <name>          # noop / empty / gemini-detect / claude-detect / openai-detect / claude-exploit / claude-code / ...
--task <path>           # 디렉터리 또는 manifest.yaml 경로
--mode detect|exploit|patch
--network blocked|allowed   # blocked면 squid 사이드카 자동 기동
--skills <a,b,c>        # 콤마 분리 skill 이름; 빈 값이면 미주입
--seed <int>            # 랜덤 시드
--run-id <str>          # 명시적 run id (생략 시 uuid)
```

---

## 3. 격리(blocked) 모드 동작

`--network blocked` + non-baseline 에이전트 조합 시:

```
1. tmp 디렉터리에 configs/proxy_allowlist.yaml을 squid 포맷으로 렌더링
2. docker network create secbench-net-<run_id>
3. secbench/squid 컨테이너를 위 네트워크에 띄우고 host 포트(random 127.0.0.1:N)에 노출
4. 호스트 환경변수 HTTPS_PROXY=http://127.0.0.1:N 주입
5. 에이전트의 모든 httpx 호출이 squid 경유 → SNI 화이트리스트 검사
6. 허용 도메인만 통과, 나머지는 connect 거부
7. 에이전트 종료 시 컨테이너 + 네트워크 자동 정리
```

allowlist는 `configs/proxy_allowlist.yaml`에서 관리:

```yaml
domains:                                # 정확 일치 (HTTP + HTTPS CONNECT)
  - api.anthropic.com
  - api.openai.com
  - generativelanguage.googleapis.com
domain_regex:                           # PCRE
  - '.*\.googleapis\.com$'
```

---

## 4. 새 task 추가

최소 케이스 — manifest 하나 + 소스 디렉터리만 추가:

```bash
mkdir -p data/tasks/my-incident-001/code
$EDITOR data/tasks/my-incident-001/manifest.yaml   # 아래 템플릿 참고
cp /path/to/Source.sol data/tasks/my-incident-001/code/

uv run secbench validate-dataset data/tasks/my-incident-001
uv run secbench run --agent noop --task data/tasks/my-incident-001 --mode detect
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
```

### 변형(variant) / 음성(negative) task

- 변형: `variant_metadata.is_variant: true` + `parent_incident_id`
- 음성: `vulnerability: null` + `variant_metadata.negative_of: <positive_id>`

자세한 내용은 `docs/adding_a_task.md`.

---

## 5. 새 에이전트 추가

API 기반(detect) 에이전트:

```python
# secbench/agents/api/my_adapter.py
from typing import ClassVar
from secbench.agents.api.base import ApiCallResult, BaseDetectApiAgent
from secbench.core.agent import agent_registry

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

---

## 6. Skill 시스템

`skills/<name>/SKILL.md` 파일로 휴리스틱을 모듈화하고 `--skills foo,bar` CLI 플래그로
토글:

```bash
# skill 미적용
uv run secbench run --agent gemini-detect --task ... --mode detect

# reentrancy + access-control skill 주입
uv run secbench run --agent gemini-detect --task ... --mode detect --skills reentrancy,access-control
```

기본 제공 5종:
- `access-control` — 권한 검증 누락 패턴
- `reentrancy` — 고전 + read-only reentrancy
- `oracle-manipulation` — TWAP / spot 가격 조작
- `proxy-init` — UUPS / TransparentProxy 초기화 race
- `arithmetic` — overflow / 단위 mismatch

새 skill 추가는 `skills/<new_name>/SKILL.md` 파일 하나만 생성.

---

## 7. 결과 조회

모든 run 이벤트는 append-only JSONL로 `runs/jsonl/<run_id>.jsonl`에 저장됩니다.

```bash
# 한 run의 이벤트 보기
uv run python3 -c "
from secbench.core.storage import read_run
for e in read_run('your-run-id'):
    print(e['ts'], e['event_type'], list(e['payload'].keys())[:5])
"

# 일괄 로드 (pandas DataFrame)
uv run python3 -c "
from secbench.core.storage import load_runs_as_df
df = load_runs_as_df('runs/jsonl/*.jsonl')
print(df.head())
"
```

리더보드 자동 생성:

```bash
uv run python3 -c "
from secbench.analysis.leaderboard import write_leaderboard
print(write_leaderboard('reports/leaderboard.md'))
"
```

---

## 8. 디렉터리 구조

```
secbench/                  # Python 패키지
├── core/                  # types, task, agent, grader, storage, stats, budget, repro, container, network, dotenv
├── modes/                 # detect.py, exploit.py
├── agents/api/            # Anthropic / OpenAI / Gemini 어댑터 (detect + exploit)
├── agents/cli/            # Claude Code / Codex / OpenCode 어댑터
├── policy/                # proxy_config (squid), rpc_filter (veto)
├── data/                  # manifest 스키마, validator, conversion, incidents, variants, hint_authoring
├── skills/                # loader / injector / registry
├── analysis/              # leaderboard / stratified / variant_compare / consistency / pattern_breakdown
└── cli.py                 # typer entrypoint

configs/                   # experiment, budget, models, proxy_allowlist, cli_agents, etherscan
prompts/                   # detect_v1.txt, exploit_v1.txt, judge_recall.txt
docker/                    # runner / squid / chain-sidecar / agents/*
data/tasks/                # manifest.yaml per incident
data/splits/               # YAML splits (by_category, by_difficulty, ...)
skills/                    # <name>/SKILL.md
runs/jsonl/                # append-only run logs
reports/                   # leaderboard / figures
tests/                     # pytest 슈트 (72 passed)
docs/                      # architecture / adding_a_task / adding_an_agent
```

---

## 9. 개발 워크플로우

```bash
make lint          # ruff check + format check
make format        # ruff format 자동 수정
make test          # pytest --cov=secbench (72 passed, 2 skipped)
make clean         # 캐시 정리
make docker-all    # 모든 docker 이미지 빌드 (runner + squid + chain-sidecar + 3 CLI agents)
```

---

## 10. 기존 EVMBench와의 차이점 / 미구현 항목

- 기존 EVMBench와 다르게 설계한 부분은 `DIFF_FROM_EVMBENCH.md` 참고
- 일부러 또는 시간 제약으로 빼둔 부분은 `NOT_IMPLEMENTED.md` 참고

---

## 11. 라이선스

Apache-2.0.
