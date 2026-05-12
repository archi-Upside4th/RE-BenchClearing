# 기존 EVMBench와 secbench의 차이점

EVMBench(OpenAI Frontier Evals 산하)와 secbench는 목적이 같지만 설계 선택이
다릅니다. 아래는 "어디가 어떻게 다른지"의 빠른 매핑입니다.

---

## A. 코드/라이선스 관계

| 항목 | EVMBench | secbench |
|---|---|---|
| 코드 import / 복사 | — | **금지** (지시서 글로벌 규약). 패턴만 참고하여 모든 파일 신규 작성 |
| Python 버전 | 명시 없음 | **3.12+ 강제** (`requires-python = ">=3.12"`) |
| 의존성 매니저 | pip / setup.py | **uv** (`uv sync --all-extras`) |
| 스키마 라이브러리 | pydantic v1 | **pydantic v2** + `ConfigDict(extra="forbid")` |
| 외부 EVMBench 사용 | — | **git submodule로 pin**, `from_evmbench.py` 변환기로만 사용 |

---

## B. Task manifest 스키마

| 항목 | EVMBench | secbench |
|---|---|---|
| 스키마 정의 | `audit.py` 클래스 | `secbench/data/manifest.py` (v4, 12개 필드) |
| 필수 필드 추가 | — | `vulnerability.must_identify[]`, `success_predicate`, `hints`, `variant_metadata`, `evaluation_results` |
| `variant_metadata.negative_of` | 없음 | **신규** — positive와 minimal pair 짝짓기 |
| `hints` | 별도 파일 (`*_hints.md`) | manifest에 직접 (단일 source of truth) |
| `success_predicate` | exploit 모드 별도 설정 | manifest 내부에 `kind: balance_delta\|forge_script\|event_emission` |
| 추가 필드 거부 (`extra="forbid"`) | 느슨함 | **엄격** — 오타도 즉시 schema error |
| 교차 참조 검증 | 없음 | `variant_metadata.parent_incident_id` / `negative_of`가 데이터셋에 존재하는지 validator가 확인 |

---

## C. 네트워크 격리

| 항목 | EVMBench | secbench |
|---|---|---|
| 격리 방식 | iptables / Docker network 재배선 + HAProxy SNI peek | **Squid forward-proxy + dstdomain CONNECT 필터** |
| 호스트 권한 | iptables는 호스트 root 필요 | **호스트 권한 불필요** (HTTPS_PROXY 환경변수만으로 격리) |
| TLS MITM | peek-only (no MITM) | **MITM 안 함** (CONNECT 호스트 기반, 동일하게 안전) |
| 격리 단위 | per-run gateway 컨테이너 (internal + egress 두 네트워크) | **per-run squid 사이드카** (단일 네트워크 + host 포트 노출) |
| 차단 검증 | `verify_gateway_enforcement` 함수 | **`curl`로 직접 검증** (allow=200, block=connection-refused) |

→ secbench는 squid 표준만으로 단순화하고, "에이전트 = harness 내부 Python 프로세스"라는 가정 하에
호스트 NAT 권한 없이도 의도된 격리를 제공합니다.

---

## D. RPC veto (exploit 모드)

| 항목 | EVMBench | secbench |
|---|---|---|
| 차단 대상 | `anvil_*`, `hardhat_*` 등 | 동일 + `evm_setNextBlockTimestamp`, `evm_mine` 명시 |
| 구현 | 자체 oai_proxy 기반 | **aiohttp 200줄 reverse proxy** (`secbench/policy/rpc_filter.py`) |
| 거부 로그 | 자체 포맷 | **JSONL on_deny 콜백** (사용자 등록 가능) |
| Forge 그레이더 fork 동작 | 새 fork 띄움 가능 | **기존 anvil RPC 재사용** (`--rpc-url $RPC --skip-simulation`) — 새 fork 안 띄움 (v3 spec C.4) |

---

## E. Detect grader

| 항목 | EVMBench | secbench |
|---|---|---|
| 채점 방식 | 단일 LLM judge | **3-layer Hybrid** — `ClaimMatch`(결정적) → `RecallJudge`(LLM) → 합성 `HybridGrader` |
| 결정적 매칭 | 없음 | `must_identify` 단위 — file+function = strong, pattern_label = medium |
| Judge 비용 절약 | 없음 | **`llm_calls_saved` 카운터** — Layer 1 통과 시 LLM 호출 skip |
| Majority vote | 옵션 없음 | **`n_votes` 파라미터** 지원 (3회 다수결 등) |
| Judge 백엔드 추상화 | 모델 박힘 | **`JudgeBackend` ABC** — `configs/models.yaml`로 모델 갈아끼움 |

---

## F. Exploit grader

| 항목 | EVMBench | secbench |
|---|---|---|
| 판정 클래스 | Success / Fail | **Success / Partial / Fail 3-class** (`balance_delta`의 50% 임계로 Partial) |
| Predicate 종류 | balance / event | **balance_delta + forge_script + event_emission** 3종 dispatch |
| 새 fork 필요 여부 | 가끔 띄움 | **기존 anvil 그대로 사용** (state isolation 없음) |

---

## G. Agent 인터페이스

| 항목 | EVMBench | secbench |
|---|---|---|
| AgentAdapter ABC | 있음 | 있음 + **`supported_modes` ClassVar 강제** + `UnsupportedModeError` |
| Registry | dict 기반 | **`AgentRegistry` 클래스** + 이름 충돌 검출 + `list_names()` |
| Detect base의 hint/skill 주입 | 어댑터별로 산재 | **base.py 단일 지점** — `{{HINT_BLOCK}}` / `{{SKILL_BLOCK}}` placeholder, 중복 주입 방지 |
| Multi-turn exploit base | 있음 | 있음 + **turn마다 budget check_and_charge / reconcile** (D.5 신규 API) |
| CLI 어댑터 옵션 | Python 코드에 하드코딩 | **`configs/cli_agents.yaml`로 분리** — Python 코드에 CLI 플래그 한 줄도 박혀있지 않음 |

---

## H. Budget / 비용 관리

| 항목 | EVMBench | secbench |
|---|---|---|
| 한도 종류 | 없음 | **daily_limit_usd + total_limit_usd** 동시 |
| 호출 패턴 | 사후 집계 | **`check_and_charge` (예약) + `reconcile` (실제값 보정)** 2-step (D.5 v3) |
| Detect 호출 단위 | — | task당 1회 |
| Exploit 호출 단위 | — | **turn마다** |
| 한도 초과 시 동작 | 없음 | `BudgetDecision.DENY` → `stopped_reason="budget"` graceful stop |
| 모델별 breakdown | — | `summary().by_model` 노출 |

---

## I. Skill 시스템 (v3 신규)

| 항목 | EVMBench | secbench |
|---|---|---|
| 기능 | 없음 | **`skills/<name>/SKILL.md`** + frontmatter + body |
| CLI 토글 | — | **`--skills foo,bar`** → `RunContext.skills` |
| 주입 지점 | — | base.py 단일 (B.8/C.6 모두) — 중복 주입 방지 assert |
| 기본 제공 | — | access-control / reentrancy / oracle-manipulation / proxy-init / arithmetic 5종 |

---

## J. 데이터셋 (Negative + Variant + Contamination)

| 항목 | EVMBench | secbench |
|---|---|---|
| Negative sample | 별도 처리 안 함 | **11개 카테고리** (`secbench/data/adversarial.py`) + `negative_of` 짝짓기 |
| Variant 생성 | 일부 manual | **`rename_symbols` / `transfer_to_call` / `reformat_whitespace`** 헬퍼 |
| Contamination check | 수동 | **자동 — 모델별 cutoff_date 비교 → `contamination_free_for: [models]` 자동 생성** (E.2 v3) |
| Hint authoring | 자유 형식 | **`Hint.level Literal[full_disclosure, contract_hint, code_only, minimal]`** 강제 |

---

## K. 분석 / 리포트

| 항목 | EVMBench | secbench |
|---|---|---|
| Bootstrap CI | scipy 기반 | **numpy only** (scipy 의존성 0) |
| Cluster bootstrap | 없음 | **`cluster_bootstrap_ci`** — incident 단위 클러스터 리샘플링 |
| Pair confusion | 없음 | **4-class** (both / pos-only / neg-only / both-wrong) on minimal pairs |
| Consistency | 없음 | **Cohen's kappa + Krippendorff's alpha** (nominal) 둘 다 |
| Variant compare | 없음 | parent vs variant 점수 delta — **contamination 의심 신호** |

---

## L. 스토리지 / 재현성

| 항목 | EVMBench | secbench |
|---|---|---|
| Run 저장소 | DB | **append-only JSONL** + filelock + thread lock (SQLite 인덱스 없음) |
| 일괄 분석 | 자체 도구 | **`load_runs_as_df` (pandas lazy import)** — `runs/jsonl/*.jsonl` glob 지원 |
| Repro 메타 | 일부 | **`ReproMeta`** — git SHA + foundry version + image digest + model fingerprint + seed + allowlist hash |

---

## M. 운영 / 디버깅

| 항목 | EVMBench | secbench |
|---|---|---|
| `.env` 로딩 | 외부 도구 | **`secbench.core.dotenv`** (의존성 0줄, 내장) |
| Docker daemon 미설치 시 | 에러 | **`DockerDaemonUnavailable` 명시적 예외** + 사용자 친화 메시지 |
| Squid 컨테이너 | 항상 띄움 | **on-demand** (`--network blocked` + non-baseline 에이전트 조합 시에만) |

---

## N. 코드 라인 수 (참고)

| 모듈 | LOC (대략) |
|---|---|
| `secbench/core/` (types/task/agent/grader/storage/stats/budget/container/network/dotenv/repro) | ~900 |
| `secbench/modes/detect.py` + `exploit.py` | ~400 |
| `secbench/agents/*` (5 API + 3 CLI + base들) | ~500 |
| `secbench/policy/` (proxy_config + rpc_filter) | ~250 |
| `secbench/skills/` | ~100 |
| `secbench/analysis/` | ~250 |
| `secbench/data/` (manifest + validator + conversion + adversarial + variants + hint_authoring + scraper + contamination) | ~500 |
| 테스트 | ~700 |
| 총 | **~3500 LOC** |

EVMBench는 수만 LOC 규모. secbench는 v3 spec의 핵심 인프라만 최소로 재작성한 슬림 구현.
