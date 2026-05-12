# 의도적/시간상 미구현 항목과 이유

지시서 v3 대비, **코드 또는 도구 형태로 완성되지 않은 부분**의 솔직한 목록입니다.
"실험은 충분히 돌아가지만 production 가기 전엔 살펴봐야 할 곳" 카탈로그.

---

## 🟥 데이터 정책 / 큐레이션 (코드는 있고 데이터가 없음)

### N-1. EVMBench 실제 변환 미수행
- **있음**: `secbench/data/conversion/from_evmbench.py` (변환 함수)
- **없음**: `frontier-evals/` git submodule 실제 init + 10개 task 변환
- **사유**: 변환 자체는 코드만 있으면 즉시 가능. submodule pin과 호환성 결정은 사용자 측에서 EVMBench 라이선스/태그를 골라야 하는 외부 결정 사항.
- **이렇게 풀면 됨**:
  ```bash
  git submodule add https://github.com/openai/frontier-evals
  make sync-evmbench
  ```

### N-2. 22개 ClaraHacks 실제 사고 task 미등록
- **있음**: ClaraHacks JSON 인덱스(별도 위치) + 변환 패턴 (`from_evmbench.py`처럼)
- **없음**: `from_clarahacks.py` converter, 22 task의 `data/tasks/ch-XXXX/manifest.yaml`
- **사유**: 작업 지시서 E.2 — "Manual curation 기반". 자동화 가능 부분은 정의했지만, ClaraHacks 입력 데이터를 v4 manifest로 일괄 변환하는 컨버터는 시간 부족으로 미작성.
- **이렇게 풀면 됨**: ~80 LOC 컨버터 추가 (이전 채팅에서 패턴 논의함).

### N-3. 25개 negative + 30개 variant task 미생성
- **있음**: 11개 negative 카테고리 정의 (`secbench/data/adversarial.py`), 변형 헬퍼 (`secbench/data/variants.py`)
- **없음**: `data/tasks/negatives/<id>/` 25개, `data/tasks/incidents-variants/<id>/` 30개의 실제 task 파일
- **사유**: 수동 큐레이션 작업. 자동 생성 불가능한 항목(minimal pair 의미 보존).

### N-4. Etherscan contamination 자동 분류 실제 수행
- **있음**: `EtherscanClient` + rate-limit + cache, `annotate_contamination` 함수
- **없음**: 실제 사고 20건의 tx_hash → block timestamp 조회 → split YAML 생성
- **사유**: ETHERSCAN_API_KEY 필요 + 20개 사고 입력 데이터 필요. 두 가지 모두 사용자 측 입력.

---

## 🟧 인프라 동작 (코드는 있고 docker daemon 등 환경이 필요)

### N-5. Docker 라이브 격리 실험 (실제 컨테이너 띄워 검증)
- **있음**: `BlockedNetwork` 모듈, `secbench/squid` Docker 이미지, 격리 PoC 실제 검증
- **상태**: ✅ 본 환경에서 실제 squid 사이드카 띄워 Gemini 호출은 통과 / github.com 차단 확인
- **미확인**: B.3의 `RunNetwork` (multi-container 시나리오), C.3의 ExploitEnvironment 4-container 합주
- **사유**: detect 모드는 호스트-side `BlockedNetwork`만으로 충분. RunNetwork는 CLI 에이전트가 별도 컨테이너에서 돌 때 필요.

### N-6. Detect 모드 CLI 에이전트(claude-code/codex/opencode) 실제 호출
- **있음**: 어댑터 코드, Dockerfile, `configs/cli_agents.yaml`
- **없음**: 각 CLI 도구의 stable tool-restriction 플래그 손 검증
- **사유**: 작업 지시서 #8에 명시된 "Claude Code CLI의 현재 stable tool-restriction 인터페이스를 PR 진행 전 손으로 한 번 확인"이 환경 제약(실제 CLI 도구 미설치)으로 불가.
- **현재 값**: `--dangerously-skip-permissions --no-web` (placeholder, 운영 전 확인 필요)

### N-7. Exploit 모드 end-to-end 실험
- **있음**: `ExploitEnvironment` 코드, anvil sidecar Dockerfile, veto proxy, ForgeTestGrader
- **없음**: anvil + veto + squid + agent 4-container 동시 기동 라이브 검증
- **사유**: Docker daemon이 본 세션 중반에 들어와서야 켜졌고, 시간 제약으로 detect 격리만 검증.
- **이렇게 풀면 됨**: `make docker-all`로 모든 이미지 빌드 → 임의 fork_block_number로 ExploitEnvironment 띄우기.

---

## 🟨 API 어댑터 부분 구현

### N-8. Anthropic / OpenAI 실제 API 호출 미연결
- **있음**: `claude_adapter.py`, `openai_adapter.py`, `claude_exploit.py`, `openai_exploit.py` 어댑터 + 등록
- **없음**: 각 `_call_api` 메소드의 실제 HTTP 호출 본문 (현재는 키 없으면 dry-run, 키 있어도 placeholder 응답)
- **사유**: Gemini 어댑터(`gemini_adapter.py`)만 시간 내에 실제 wiring 완료. 사용자 요청이 "free tier API key로 테스트"였고 Gemini만 무료라 우선순위가 거기로 갔음.
- **이렇게 풀면 됨**: `gemini_adapter._call_api`와 동일 패턴으로 ~30 LOC 추가:
  - Claude: `https://api.anthropic.com/v1/messages` POST, header `x-api-key`
  - OpenAI: `https://api.openai.com/v1/chat/completions` POST, header `Authorization: Bearer`

### N-9. Recall Judge LLM 백엔드 실제 wiring
- **있음**: `JudgeBackend` ABC, `_StubBackend` (테스트용), `RecallJudge` 클래스
- **없음**: 실제 모델 호출 백엔드 (Claude/Gemini judge 등)
- **사유**: N-8과 동일 - 어댑터 wiring 진척 따라.
- **이렇게 풀면 됨**: `JudgeBackend.complete(prompt)`를 구현한 클래스 하나 추가. 같은 httpx 패턴.

---

## 🟦 분석 / 리포트 (실제 run 데이터 필요)

### N-10. F.2-F.5 — Stratified / Pattern breakdown 실 리포트
- **있음**: 모듈 코드 (`stratified.py`, `pattern_breakdown.py`, `consistency.py`, `variant_compare.py`)
- **없음**: 실제 다수의 graded run JSONL → 카테고리 × 난이도 매트릭스, FP 분류
- **사유**: 의미 있는 리포트를 만들려면 (a) 진짜 task 다수 (b) 진짜 LLM 어댑터 wiring (c) 다수 run 실행 — 모두 N-1/N-2/N-8에 의존.

### N-11. Leaderboard에 cluster bootstrap 미연결
- **있음**: `cluster_bootstrap_ci` 함수 (`secbench/core/stats.py`)
- **없음**: `leaderboard.py:build_leaderboard`가 일반 bootstrap만 사용
- **사유**: cluster 단위(=incident 단위) 리샘플링은 다수 trial × 다수 incident 데이터가 모인 후에 의미. 현 데이터셋에 trial이 부족.
- **이렇게 풀면 됨**: `build_leaderboard`에서 incident_id를 클러스터로 사용하도록 5줄 수정.

---

## 🟪 모드 / 기능 미구현

### N-12. Patch 모드 미구현
- **있음**: `EvalMode.PATCH` enum 값만
- **없음**: patch grader, patch flow, patch-tasks split 등 전부
- **사유**: 지시서 v3에서 patch는 EVMBench 호환성 차원에서 언급만 되고 상세 사양이 없음. detect/exploit 두 모드 우선 완성.

### N-13. CLI `--split <name>` 옵션
- **있음**: split YAML 파일들 (`data/splits/*.yaml`), `emit_split_for_model` 헬퍼
- **없음**: `secbench run --split <path>` 또는 `--split <name>` 로 task 다수를 일괄 실행하는 CLI 플래그
- **사유**: 지시서 A.7이 단일 (agent, task) trial만 명세. 일괄 실행은 후속.
- **이렇게 풀면 됨**: `cli.py run`을 fan-out하는 `secbench batch` 명령 추가 (~50 LOC).

### N-14. C.2 veto 거부 로그 자동 JSONL wiring
- **있음**: `RpcVeto.cfg.on_deny` 콜백 훅
- **없음**: `ExploitEnvironment`가 veto를 띄울 때 `on_deny=writer.write_event` 자동 연결
- **사유**: 콜백 인터페이스는 충분 — 실제 wiring은 ExploitEnvironment를 실 컨테이너 환경에서 띄워보면서 추가하는 게 자연스러움.

### N-15. CLI agent의 격리 모드 미연결
- **있음**: `BlockedNetwork` (호스트-side), CLI 어댑터들의 `BaseCliAgent`
- **없음**: CLI 에이전트가 별도 컨테이너에서 돌 때 같은 docker network에 합류하는 코드
- **사유**: 현재 `--network blocked`는 API 어댑터(harness 내부 httpx)만 격리. CLI 에이전트는 그 자체로 별 프로세스인데 동일 squid 네트워크 합류 로직이 미연결.
- **이렇게 풀면 됨**: `BlockedNetwork` 인스턴스의 network_name을 `BaseCliAgent`의 docker.containers.run에 network 인자로 전달.

### N-16. Squid SSL bump (peek-and-splice) 미사용
- **있음**: 코드는 forward-proxy `dstdomain CONNECT` 필터링으로 단순화
- **없음**: 작업 지시서 B.2 원안인 `ssl::server_name`(SNI peek) + ssl-bump
- **사유**: squid-openssl의 ssl-bump를 SSL bump 모드 없이 사용하는 게 의외로 복잡(CA cert 생성/마운트). `httpx` 클라이언트는 CONNECT host와 SNI가 항상 같으므로 동등한 보안.
- **차이**: 악의적 클라이언트가 CONNECT는 허용 도메인으로 보내고 실제 TLS SNI에선 다른 호스트를 협상하는 시나리오. secbench의 위협 모델(harness 내부 httpx만 호출)에선 발생 불가.

### N-17. D.6 repro 메타가 run JSONL header에 자동 기록되지 않음
- **있음**: `ReproMeta` 데이터클래스 + `capture()` 함수
- **없음**: `secbench run` 시작 시 `capture()`를 호출해서 `run_start` 또는 별도 `repro` 이벤트로 기록
- **사유**: `run_start` 이벤트는 이미 기록되지만 repro 메타 자체(git SHA, foundry version, image digest)는 누락.
- **이렇게 풀면 됨**: `cli.py:run`의 `run_start` 직후 `writer.write_event("repro", capture(seed=seed).to_payload())` 5줄 추가.

---

## 🟫 라이브러리 / 정리

### N-18. mypy strict
- **있음**: `pyproject.toml`에 mypy 설정
- **상태**: `strict = false`, 일부 type ignore 코멘트 사용
- **사유**: 시간 제약. pydantic v2의 Literal 타입이 mypy strict와 잘 안 맞는 경우 다수.

### N-19. requirements pin (uv.lock 외부 노출)
- **있음**: `uv.lock`
- **없음**: `pip install`만으로 결정적 환경 재현
- **사유**: uv 사용을 전제. pip-only 사용자엔 `requirements.txt` 별도 export 필요.

---

## 우선순위 표 (production 가기 전 채울 순서)

| 순서 | 항목 | 추정 작업량 |
|---|---|---|
| 1 | N-8 Anthropic/OpenAI 실제 API 호출 | ~60 LOC (각 30) |
| 2 | N-17 Repro 메타 자동 기록 | 5 LOC |
| 3 | N-14 veto on_deny JSONL wiring | 10 LOC |
| 4 | N-13 `secbench batch` 명령 | ~50 LOC |
| 5 | N-2 ClaraHacks converter | ~80 LOC |
| 6 | N-15 CLI agent의 blocked 네트워크 합류 | ~30 LOC |
| 7 | N-6 Claude Code CLI 플래그 실 검증 | 외부 작업 (수동) |
| 8 | N-7 Exploit end-to-end 라이브 검증 | 외부 작업 (수동) |
| 9 | N-1 EVMBench submodule + 변환 실행 | 외부 작업 |
| 10 | N-11 Cluster bootstrap leaderboard 연결 | ~5 LOC |

---

## 절대 안 하기로 한 것 (의도적 누락)

| 항목 | 사유 |
|---|---|
| **EVMBench 코드 직접 import / 복사** | 지시서 글로벌 규약 — 패턴만 참고, 모두 재작성 |
| **모델 ID / API endpoint / CLI 플래그 코드 하드코딩** | Vendor lock-in 회피 (지시서) — 모두 `configs/*.yaml`에서 주입 |
| **SQLite 인덱스** | 지시서 A.4 — JSONL 단순화, pandas로 lazy load |
| **scipy 의존성** | 지시서 A.6 — numpy로만 구현 |
| **Patch 모드 임시 구현** | 지시서 v3 사양이 부족 — `EvalMode` enum만 보존하고 채우지 않음 |
| **TLS MITM (squid bump)** | 위협 모델 불일치 + CA cert 운영 부담 (N-16 참고) |
