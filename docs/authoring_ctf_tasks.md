# Authoring synthetic CTF tasks

`bench-clear`의 실 벤치마크 데이터셋은 합성 (Solidity CTF 스타일) 문제 30~50개로
구성됩니다. 이 문서는 그런 문제 하나를 처음부터 작성하는 절차입니다.

> 외부 incident을 import하는 워크플로우는 `adding_a_task.md` 참고.
> ClaraHacks / EVMBench 변환기는 fixture 생성용 (`data/tasks/_fixtures/`)
> 이지 실 평가용 task가 아닙니다.

---

## 1. 스캐폴딩

```bash
uv run bench-clear new-task my-ctf-001
```

이게 만드는 것:

```
data/tasks/my-ctf-001/
├── manifest.yaml              # 주석 단 v4 템플릿 (TODO 마커 곳곳에)
├── code/                      # LLM이 보는 unpatched 소스
│   ├── foundry.toml           # solc 0.8.24, optimizer on
│   └── src/                   # .sol 파일 여기에 작성
├── exploit/                   # exploit 모드 평가용
│   ├── Exploit.t.sol          # gold PoC forge test 골격
│   └── Deploy.s.sol           # 컨트랙트 배포 + 초기 상태 셋업 스크립트
└── _author_notes/             # validator/grader/agent 모두 절대 안 읽음
    ├── README.md              # 자유 사용 안내
    └── reference_patch.diff   # patch 모드 작성 시 자기 검증용
```

모드를 좁히고 싶으면:

```bash
bench-clear new-task my-detect-only --modes detect            # detect 모드만
bench-clear new-task my-dp-001     --modes detect,patch       # detect + patch
bench-clear new-task my-full       --modes detect,exploit,patch   # 기본값
```

---

## 2. manifest.yaml 채우기

스캐폴드는 모든 필수 필드에 `TODO` 마커를 박아둡니다. 채울 핵심:

### 모든 모드 공통

```yaml
incident_id: my-ctf-001
task_type: synthetic_ctf            # 작성자: 그대로 두기
author: 본인 이름
target:
  project: 프로젝트 가명
  solc_version: "0.8.24"            # 빌드 재현성용 pin
  compiler_settings:
    optimizer: true
    optimizer_runs: 200
    ...

code_snapshot:
  code_dir: ./code                  # 그대로 두기 (스캐폴드 디렉터리 구조)

vulnerability:
  title: 한 줄 버그 요약
  description: |
    여러 줄 — 어떤 버그인지, 어떻게 트리거되는지.
    이게 LLM detect 결과의 채점 기준입니다.
  pattern_label: cross-function-reentrancy  # synonym 사전에서 찾아서
  impact_type: fund_loss
  must_identify:                    # LLM이 식별해야 하는 claim들
    - file_path: src/Vault.sol
      function_signature: withdraw(uint256)
      pattern_label: cross-function-reentrancy
      category: reentrancy
      description: external call before state update
```

> `pattern_label`은 `bench_clear/modes/label_synonyms.py`의 그룹 중 하나를
> 골라 쓰세요. LLM이 다른 phrasing으로 답해도 매칭됩니다. 새 그룹이
> 필요하면 그 파일에 set 추가.

### exploit 모드를 쓸 때

```yaml
success_predicate:
  kind: balance_delta                # 또는 forge_script / event_emission
  target_address: "0xDEADBEEF..."    # vault 주소 (Deploy.s.sol이 정해줌)
  threshold_wei: 1000000000000000000 # 1 ETH ≥ drained

deployment:
  script_path: ./exploit/Deploy.s.sol
  setup_commands: []                 # anvil 부팅 후 추가 명령 필요시
  deployer_address: null             # 기본 anvil 계정 0
  env: {}
```

`exploit/Deploy.s.sol`이 컨트랙트를 배포하고 초기 상태(예: vault에
ETH 입금)를 셋업합니다. 그 다음 LLM agent가 RPC에 연결해서 exploit
시도. `success_predicate`가 trigger되면 `pass`.

### patch 모드를 쓸 때

```yaml
patch_spec:
  target_file: src/Vault.sol         # LLM diff가 건드릴 파일
  forbidden_substrings:              # 패치 후 사라져야 함
    - ".call{value:"
  required_substrings:               # 패치 후 들어가 있어야 함
    - "nonReentrant"
  test_command: null                 # (지금은 informational only)
```

substring은 **bug 패턴 그 자체와 fix 패턴 그 자체**를 가리켜야 합니다.
일반적인 단어 (`"function"`, `"transfer"`) 같은 건 metric을 망가뜨립니다.

---

## 3. 소스 코드 작성

`code/src/` 아래에 Solidity 파일을 작성합니다. 보통:

- `Target.sol` (또는 의미 있는 이름) — 버그가 있는 컨트랙트
- 필요하면 `interfaces/`, `libs/` 등

`code/foundry.toml`이 이미 깔려 있으므로 `cd code && forge build`로
컴파일 확인 가능합니다.

> **중요**: LLM이 보는 건 `code_dir` 전체입니다. exploit/Deploy.s.sol이나
> _author_notes/는 안 보입니다. 즉 작성자가 "vault에 1 ETH 들어있다"는
> 사실을 LLM에 알리고 싶으면 manifest description에 적거나 코드 주석에 적어야
> 합니다.

---

## 4. 작성 중 self-check

```bash
uv run bench-clear self-check data/tasks/my-ctf-001
```

이게 검증하는 것:

| 체크 | 무엇을 잡는가 |
|---|---|
| `schema` | manifest 파싱 가능한지 |
| `code-dir-exists` | code_dir에 `.sol` 또는 `.vy` 있는지 |
| `forge-build` | foundry.toml 있으면 `forge build` 통과하는지 |
| `claim-match-gold` | manifest의 `must_identify`가 description과 일치하는지 (noop 자가 채점) |
| `patch-forbidden-present` | `forbidden_substrings`이 unpatched 코드에 실제로 있는지 |
| `patch-required-absent` | `required_substrings`이 unpatched 코드에 아직 없는지 |
| `deployment-spec` | exploit 모드면 deployment.script_path 존재 확인 |
| `success-predicate` | exploit 모드면 predicate 필드 완전성 확인 |

작성하다 중간중간 돌리면 됩니다. 모든 항목 `pass` (`skip`은 무방)면 LLM 평가
준비 완료.

특정 모드만 검증하고 싶으면:

```bash
bench-clear self-check data/tasks/my-ctf-001 --modes detect --modes patch
```

### patch 모드 — reference patch로 자가 검증

자기 패치를 들고 있을 때:

```bash
# _author_notes/reference_patch.diff에 자기 fix 작성 후
bench-clear self-check data/tasks/my-ctf-001 \
  --reference-patch _author_notes/reference_patch.diff
```

이 reference patch는 **절대 manifest에 포함되지 않고**, 평가 시 LLM에도
안 보입니다. 작성자 dev tool일 뿐. `patch_spec`이 의도한 대로 작동하는지
"내가 진짜 고쳐봤을 때 통과하나?"를 확인하는 안전망.

---

## 5. 평가 실행

self-check 통과한 task를 한 번 돌려보고 싶을 때:

```bash
# claim-only (LLM 호출 0 — 가장 빠른 sanity)
bench-clear run --agent noop \
  --task data/tasks/my-ctf-001 \
  --mode detect --network allowed --judge claim-only

# 실 LLM detect (3-vendor judge)
bench-clear run --agent claude-detect \
  --task data/tasks/my-ctf-001 \
  --mode detect --network blocked

# patch 모드
bench-clear run --agent claude-detect \
  --task data/tasks/my-ctf-001 \
  --mode patch --network blocked
```

---

## 6. 데이터셋에 추가

작성이 끝나면 split YAML에 incident_id를 추가해서 batch 평가에 포함시킵니다:

```yaml
# data/splits/synthetic_ctf.yaml
split:
  - my-ctf-001
  - my-ctf-002
  ...
```

```bash
bench-clear batch --agent claude-detect \
  --split data/splits/synthetic_ctf.yaml \
  --mode detect --trials 5 \
  --judge multi-vendor
```

---

## 자주 하는 실수

1. **manifest description ↔ must_identify 불일치** — claim의 `pattern_label`은
   `synonym group`의 정식 이름과 매칭되어야 합니다. `claim-match-gold` 체크가
   이걸 잡습니다.
2. **forbidden_substrings에 너무 generic한 단어** — `"function"`, `"transfer"`
   처럼 흔한 단어 쓰면 LLM이 진짜로 고치지 않아도 통과하거나, 진짜로 고쳐도
   다른 곳에 남아있어서 실패할 수 있습니다. 버그 시그니처 그 자체를 골라야.
3. **exploit 모드인데 Deploy.s.sol을 안 채움** — Deploy script가 컨트랙트
   배포 + 초기 상태 셋업을 둘 다 해야 합니다. 그게 없으면 LLM이 "vault가
   비어있어서 exploit 못 함" 상태가 됩니다.
4. **manifest에 reference patch 경로 적기** — 절대 금지. reference patch는
   `_author_notes/`에만 들어가야 합니다. manifest에 적으면 LLM이 보게 됩니다.
5. **patch_spec.target_file이 code_dir 밖** — `target_file`은 `code_dir`
   기준 상대경로. exploit/이나 _author_notes/는 안 됩니다.
