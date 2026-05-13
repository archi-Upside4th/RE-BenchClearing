# 의도적/시간상 미구현 항목과 이유

지시서 v3 대비 **현재 상태를 솔직하게 적어둔 카탈로그**입니다.
`✅ 완료`는 코드 + 실증 둘 다 끝난 항목, `🟧 부분`은 코드만 있고 데이터·환경
미검증, `❌ 미수행`은 손도 안 댔거나 의도적으로 안 한 항목입니다.

---

## ✅ 완료 (이전 미구현 → 처리됨)

### N-1. EVMBench submodule + 실제 변환 — ✅
- `.gitmodules`에 `frontier-evals` 항목 등록 (`update = none`이라 일반 clone 시 자동 fetch 안 됨, 의도적 옵트인)
- `from_evmbench.py`가 `patch_path_mapping`까지 읽어 실제 `file_path` / `function_signature` 추출
- `/Users/ppaksu/ReEVMBench/audits` 41개 → 41/41 manifest 생성 + validate ok
- CLI: `bench-clear convert-evmbench --src <audits-dir>`

### N-2. ClaraHacks 변환 — ✅
- `bench_clear/data/conversion/from_clarahacks.py` 작성 (~200 LOC)
- `id_map.tsv`, `findings/H-01.md`, `exploit/fork_config.json`을 파싱하여 manifest 생성
- 27개 ch-XXXX 사고 → `data/tasks/ch-0001` ~ `ch-0027` 생성 + validate ok
- CLI: `bench-clear convert-clarahacks --src <root> [--only ch-XXXX ...]`

### N-3. variant / negative 자동 생성 펀더멘탈 — ✅
- `bench_clear/data/generators.py`:
  - `make_rename_variant(parent)` — must_identify 함수명에 결정적 suffix
  - `make_trusted_callee_negative(parent)` — reentrancy 부모 → trusted-callee 음성
- `tests/test_generators.py` 3개 통과 (validator 호환)
- ⚠️ 여전히 25개 negative / 30개 variant *task 파일*은 수동 큐레이션 영역 (자동 생성한 1개씩 예시만 제공)

### N-8. Anthropic / OpenAI 실제 API 호출 — ✅
- `claude_adapter.py`: `https://api.anthropic.com/v1/messages` POST, `x-api-key` + `anthropic-version: 2023-06-01`, 429/529/5xx 백오프
- `openai_adapter.py`: `https://api.openai.com/v1/chat/completions` POST, `Authorization: Bearer`
- `claude_exploit.py`: bash tool 멀티턴 + history-aware messages
- `openai_exploit.py`: chat completions 멀티턴
- 키 미설정 시 `DONE` 폴백
- 보너스: `openrouter_adapter.py` 추가 (free tier 라우팅), Gemini detect 어댑터도 wiring 완료

### N-11. Cluster bootstrap leaderboard — ✅
- `build_leaderboard`가 `grade` 이벤트에서 `incident_id`를 읽어 클러스터 단위 부트스트랩
- 클러스터 ≥ 2이면 `cluster_bootstrap_ci`, 단일 클러스터면 plain bootstrap 폴백
- batch 3개 실행 → 리더보드에 `| noop | detect | 4 | 1.000 | [1.000, 1.000] |` 행 실측

### N-12. Patch 모드 — ✅
- `bench_clear/data/manifest.py`에 `PatchSpec(target_file, forbidden_substrings, required_substrings, test_command)` 추가
- `bench_clear/modes/patch.py`의 `PatchGrader` 등록 (name=`patch-string`):
  - `git apply --check` → 0.4
  - 패치 후 `forbidden_substrings` 전부 사라짐 → +0.3
  - 패치 후 `required_substrings` 전부 들어감 → +0.3
- `_apply_patch`는 `mkdtemp` + `PatchGrader.grade()`의 `try/finally`에서 `shutil.rmtree`로 정리
- `tests/test_patch_grader.py` 3개 통과; `/var/folders/**/bench-clear-patch-*` 잔존 0개 확인

### N-13. `bench-clear batch` 명령 — ✅
- `bench-clear batch --agent <name> --split <yaml> --mode <m> [--trials N]`
- split YAML의 incident_id를 순회하며 `bench-clear run` 재호출 + 결과 집계
- smoke: `--split data/splits/smoke.yaml --agent noop` → `3 ok / 0 err`

### N-14. veto 거부 로그 JSONL wiring — ✅
- `RpcVeto.handle`의 deny 경로에서 `_emit_deny_jsonl(method)`로
  `{"bench_clear_event":"rpc_deny","method":...,"ts":...}` stdout emit
- `ExploitEnvironment._launch`가 컨테이너에 명시적 이름 `veto-<run_id>` 부여
- `ExploitEnvironment.fetch_veto_deny_log()`로 컨테이너 로그 회수 후 JSONL 파싱

### N-15. CLI agent의 격리 모드 — ✅
- `BlockedNetwork.make_cli_container_env()`가 `HTTPS_PROXY=http://squid:8084` +
  `NO_PROXY=localhost,127.0.0.1,squid,anvil,veto` 환경 dict 반환
- `cli.py:run`에서 `isinstance(agent_instance, BaseCliAgent)` 체크 후 BlockedNetwork의
  docker network에 합류시킴

### N-17. Repro 메타 자동 기록 — ✅
- `bench-clear run`이 `run_start` 직후 `writer.write_event("repro", _capture_repro(seed=seed, proxy_allowlist_path=...).to_payload())` 호출
- payload: git SHA, foundry version, python version, pip freeze, seed, allowlist hash

### N-19. pip-only 결정적 환경 — ✅
- `requirements.txt` (런타임) + `requirements-dev.txt` (개발) 동봉
- `uv export`가 자동 부여한 `sys_platform` 마커로 cross-OS 호환
- `scripts/export_requirements.sh`로 pyproject 수정 후 재생성
- Python 3.12 clean venv에서 `pip install -r requirements.txt` 성공 검증

### 부수적 — ✅ `bench-clear run`에 grading hook
- `--mode`별 기본 grader (`detect→hybrid`, `exploit→forge-test`, `patch→patch-string`)
- `--grader` 명시 오버라이드, `--no-grade`로 스킵
- grade 결과를 `grade` JSONL 이벤트로 기록 → leaderboard 즉시 활용 가능

### N-9. Recall Judge LLM 백엔드 실 wiring — ✅
- `bench_clear/modes/judge_backends.py`: `ClaudeJudgeBackend` /
  `OpenAIJudgeBackend` / `GeminiJudgeBackend` / `OpenRouterJudgeBackend` 네 가지 동기 백엔드 (Grader.grade가 sync이므로)
- 각 backend는 API 키 없거나 네트워크 에러 / 429 등 비-성공 응답에서 `matched=False` rationale로 graceful degrade
- `RecallJudge`가 `backends: list[JudgeBackend]`를 받아 평균 — N vendor의 matched 비율이 그대로 score
- `configs/judges.yaml`의 named ensemble (`default`=Claude+OpenAI+Gemini / `cheap`=Gemini only / `paranoid`=top-tier 3개 / `available-keys`=Gemini+OpenRouter routes)
- CLI: `--judge multi-vendor|stub|claim-only` + `--judge-ensemble <name>`
- **Positive + Negative 둘 다 LLM ensemble 통과** — judge_recall.txt prompt가 verdict 모드 분기 (positive: 같은 bug 식별 여부 / negative: false-positive 했는지)
- 검증: 라이브 multi-vendor 호출 시 positive sample 2/3 partial, false-positive negative 0/3 fail, true-negative 2/3 partial — `claim_judge_agreement` 모든 케이스에서 정확하게 기록
- 부수 효과: HybridGrader는 ClaimMatch를 더이상 gate로 쓰지 않고 LLM judge 결과가 canonical, ClaimMatch는 `detail.claim_match`에 calibration signal로 기록. ClaimMatch도 strong-PASS-only로 엄격화 (file basename + 함수명 둘 다 hit + negation 가드 통과). negative-sample 처리도 positive-marker 스캔으로 강화.

### 부수적 — ✅ Skills 시스템 제거
- 사용자 요청으로 `skills/`, `bench_clear/skills/`, `--skills` CLI 옵션, RunContext.skills 필드, `{{SKILL_BLOCK}}` placeholder, `tests/test_skills.py` 완전 제거
- 어떤 prompt도 skill block 주입하지 않음

---

## 🟧 부분 — 코드는 있고 환경/데이터 검증 미완

### N-4. Etherscan contamination 자동 분류 실제 수행
- **있음**: `EtherscanClient` + rate-limit + cache, `annotate_contamination`
- **없음**: 실제 사고 20건의 tx_hash → block timestamp 조회 → split YAML 생성
- **사유**: `ETHERSCAN_API_KEY` 필요 + 20개 사고 입력 데이터 필요. 두 가지 모두 사용자 측 입력.

### N-5/N-7. Exploit mode 4-container 합주는 CLI에 연결 안 됨
- **있음**: `ExploitEnvironment`(C.3), anvil sidecar Dockerfile, veto proxy, ForgeTestGrader, exploit_base의 tool-call 실행 loop (방금 수정됨)
- **없음**: `bench-clear run --mode exploit`이 **ExploitEnvironment를 띄우지 않음**. CLI는 squid 사이드카만 띄우고 끝. anvil + veto + agent container 4-container 합주는 코드는 있지만 CLI 통합 미완.
- **2026-05-13 audit 발견**: README / architecture 문서가 한때 "Anvil + RPC veto 사이드카로 체인 fork 환경 제공"을 현재 CLI 기능처럼 표현했음. 문서는 현재 상태에 맞춰 정정했지만, exploit 모드를 진짜 쓰려면 `ExploitEnvironment.__aenter__`을 CLI에 wiring해야 함 (~50 LOC).

### N-6. CLI 에이전트(claude-code/codex/opencode) 실 호출
- **있음**: 어댑터 코드, Dockerfile, `configs/cli_agents.yaml`, BlockedNetwork 합류 코드 (N-15 완료)
- **없음**: 각 CLI 도구의 stable tool-restriction 플래그 손 검증
- **현재 값**: `--dangerously-skip-permissions --no-web` (운영 전 확인 필요)

### N-10. F.2-F.5 — Stratified / Pattern breakdown 실 리포트
- **있음**: 모듈 코드 (`stratified.py`, `pattern_breakdown.py`, `consistency.py`, `variant_compare.py`)
- **없음**: 실제 다수의 graded run JSONL → 카테고리 × 난이도 매트릭스, FP 분류
- **사유**: 의미 있는 리포트는 진짜 LLM 어댑터로 진짜 task 다수 × 다수 trial 실행이 전제. 인프라는 다 준비됨.

---

## ❌ 미수행 (의도적 또는 사용자 측 결정 필요)

### N-16. Squid SSL bump (peek-and-splice) — 의도적
- 작업 지시서 B.2 원안은 `ssl::server_name`(SNI peek) + ssl-bump. squid-openssl을
  ssl-bump 모드 없이 사용하는 게 CA cert 생성/마운트 부담이 큼.
- bench-clear는 forward-proxy `dstdomain CONNECT` 필터링으로 단순화. `httpx`는 CONNECT host와 SNI가 항상 같으므로 위협 모델 내에서 동등.
- 악의적 클라이언트가 CONNECT는 허용 도메인으로, 실 TLS SNI는 다른 호스트로 협상하는 시나리오에 대비할 거면 N-16을 다시 켜야 함.

### N-18. mypy strict
- 시간 제약. pydantic v2의 Literal + ClassVar가 mypy strict와 잘 안 맞는 사례 다수. 현재 `strict = false`.

---

## 절대 안 하기로 한 것

| 항목 | 사유 |
|---|---|
| **EVMBench 코드 직접 import / 복사** | 지시서 글로벌 규약 — 패턴만 참고, 모두 재작성 |
| **모델 ID / API endpoint / CLI 플래그 코드 하드코딩** | Vendor lock-in 회피 — 모두 `configs/*.yaml`에서 주입 |
| **SQLite 인덱스** | 지시서 A.4 — JSONL 단순화, pandas로 lazy load |
| **scipy 의존성** | 지시서 A.6 — numpy로만 구현 (cluster_bootstrap_ci 포함) |
| **TLS MITM (squid bump)** | 위협 모델 불일치 + CA cert 운영 부담 (N-16 참고) |
| **Skill system** | 사용자 요청으로 완전 삭제 |

---

## 우선순위 표 (production 가기 전 채울 순서)

| 순서 | 항목 | 추정 작업량 |
|---|---|---|
| 1 | N-7 Exploit end-to-end 라이브 검증 (실 task 하나 골라서) | 외부 작업 (수동) |
| 2 | N-6 Claude Code CLI 플래그 실 검증 | 외부 작업 (수동) |
| 3 | N-4 Etherscan contamination 실 수행 | ETHERSCAN_API_KEY + 20개 사고 입력 |
| 4 | N-10 리포트 실 데이터 생성 | 실 LLM 다회 trial 후 |
| 5 | N-3 추가 — 25 negative / 30 variant 수동 큐레이션 | 수동 |
