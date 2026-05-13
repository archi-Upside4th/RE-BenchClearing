# 기존 EVMBench와 bench-clear의 차이점

EVMBench(OpenAI Frontier Evals 산하)와 bench-clear는 목적이 같지만 설계 선택이
다릅니다. 아래는 "어디가 어떻게 다른지"의 빠른 매핑입니다.

---

## A. 코드/라이선스 관계

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 코드 import / 복사 | — | **금지** (지시서 글로벌 규약). 패턴만 참고하여 모든 파일 신규 작성 |
| Python 버전 | 명시 없음 | **3.12+ 강제** (`requires-python = ">=3.12"`) |
| 의존성 매니저 | pip / setup.py | **uv** (`uv sync --all-extras`) + pip 호환 `requirements.txt` 동봉 |
| 스키마 라이브러리 | pydantic v1 | **pydantic v2** + `ConfigDict(extra="forbid")` |
| 외부 EVMBench 사용 | — | **git submodule(`update=none`)로 advisory pin**, `from_evmbench.py` 변환기로만 사용. 41/41 audits 변환 검증 완료 |

---

## B. Task manifest 스키마

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 스키마 정의 | `audit.py` 클래스 | `bench_clear/data/manifest.py` (v4, 13개 필드) |
| 필수 필드 추가 | — | `vulnerability.must_identify[]`, `success_predicate`, `patch_spec`, `hints`, `variant_metadata`, `evaluation_results` |
| `variant_metadata.negative_of` | 없음 | **신규** — positive와 minimal pair 짝짓기 |
| `hints` | 별도 파일 (`*_hints.md`) | manifest에 직접 (단일 source of truth) |
| `success_predicate` | exploit 모드 별도 설정 | manifest 내부에 `kind: balance_delta\|forge_script\|event_emission` |
| `patch_spec` | 없음 | **신규** — `target_file`, `forbidden_substrings`, `required_substrings`, `test_command` (patch 모드용) |
| 추가 필드 거부 (`extra="forbid"`) | 느슨함 | **엄격** — 오타도 즉시 schema error |
| 교차 참조 검증 | 없음 | `variant_metadata.parent_incident_id` / `negative_of`가 데이터셋에 존재하는지 validator가 확인 |

---

## C. 네트워크 격리

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 격리 방식 | iptables / Docker network 재배선 + HAProxy SNI peek | **Squid forward-proxy + dstdomain CONNECT 필터** |
| 호스트 권한 | iptables는 호스트 root 필요 | **호스트 권한 불필요** (HTTPS_PROXY 환경변수만으로 격리) |
| TLS MITM | peek-only (no MITM) | **MITM 안 함** (CONNECT 호스트 기반, 동일하게 안전) |
| 격리 단위 | per-run gateway 컨테이너 (internal + egress 두 네트워크) | **per-run squid 사이드카** (단일 네트워크 + host 포트 노출) |
| CLI 에이전트 합류 | 별도 네트워크 가교 | **`BlockedNetwork.make_cli_container_env()` 한 번** — CLI agent 컨테이너가 squid alias로 합류 |
| 차단 검증 | `verify_gateway_enforcement` 함수 | **OpenRouter 실호출 + squid 사이드카 통과 JSONL** (`runs/jsonl/openrouter-clean-001.jsonl`) |

→ bench-clear는 squid 표준만으로 단순화하고, "에이전트 = harness 내부 Python 프로세스
또는 같은 docker network 내 CLI 컨테이너"라는 가정 하에 호스트 NAT 권한 없이도
의도된 격리를 제공합니다.

---

## D. RPC veto (exploit 모드)

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 차단 대상 | `anvil_*`, `hardhat_*` 등 | 동일 + `evm_setNextBlockTimestamp`, `evm_mine` 명시 |
| 구현 | 자체 oai_proxy 기반 | **aiohttp 200줄 reverse proxy** (`bench_clear/policy/rpc_filter.py`) |
| 거부 로그 | 자체 포맷 | **JSONL `bench_clear_event=rpc_deny` stdout emit** → `ExploitEnvironment.fetch_veto_deny_log()`로 컨테이너 로그 회수 |
| Forge 그레이더 fork 동작 | 새 fork 띄움 가능 | **기존 anvil RPC 재사용** (`--rpc-url $RPC --skip-simulation`) — 새 fork 안 띄움 (v3 spec C.4) |

---

## E. Detect grader

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 채점 방식 | 단일 LLM judge | **Cross-vendor 3-judge ensemble (Claude+OpenAI+Gemini) 평균** — `HybridGrader`가 LLM judge 결과를 canonical score로 사용 |
| 결정적 매칭 위치 | gate (pass/fail 분기) | **auxiliary signal** — `ClaimMatchGrader`는 strong PASS(file basename + 함수명 동시 hit, negation 가드 통과)만 기록, gate 안 함 |
| Vendor self-bias | 동일 vendor judge 시 자기-output에 관대 | **3 vendor 평균으로 상쇄** — 2/3 합의 필요 |
| 깐깐함 vs 관대 트레이드오프 | 한쪽으로 고정 | **3-judge 평균이 canonical, deterministic은 calibration signal** — `grade.detail.claim_judge_agreement`로 둘이 어긋난 case 추적 |
| Judge 백엔드 추상화 | 모델 박힘 | **`JudgeBackend` ABC** + `configs/judges.yaml`의 named ensemble (`default`/`cheap`/`paranoid`) |
| 부분 점수 | 없음 (pass/fail) | **n/N matched** — 3/3=pass, 2/3·1/3=partial, 0/3=fail |
| Negation guard | 없음 | `pattern_label`이 `"no X here"` 같은 negation 안에 있으면 hit 무효화 |
| Pattern 동의어 처리 | 없음 | hyphen/space/underscore 정규화 + 손-큐레이트된 synonym 사전 |
| CI 모드 (LLM 호출 0) | 없음 | `--judge claim-only` — deterministic만 사용 |
| Broken backend 처리 | 전체 fail | **graceful** — 깨진 backend 한 개는 non-match 1표로 카운트, 나머지 ensemble 계속 진행 |

---

## F. Exploit grader

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 판정 클래스 | Success / Fail | **Success / Partial / Fail 3-class** (`balance_delta`의 50% 임계로 Partial) |
| Predicate 종류 | balance / event | **balance_delta + forge_script + event_emission** 3종 dispatch |
| 새 fork 필요 여부 | 가끔 띄움 | **기존 anvil 그대로 사용** (state isolation 없음) |

---

## F-bis. Patch grader (신규)

| 항목 | EVMBench | bench-clear |
|---|---|---|
| Patch 모드 grader | 없음 | **`PatchGrader` (`name=patch-string`)** — `git apply --check` + forbidden/required substring 검사 |
| Agent 출력 형식 | — | `output.parsed["patch"]` 또는 ``` ```diff ``` 펜스 |
| 격리 정리 | — | `mkdtemp` + `try/finally`의 `shutil.rmtree`로 tmp 누수 0 보장 |

---

## G. Agent 인터페이스

| 항목 | EVMBench | bench-clear |
|---|---|---|
| AgentAdapter ABC | 있음 | 있음 + **`supported_modes` ClassVar 강제** + `UnsupportedModeError` |
| Registry | dict 기반 | **`AgentRegistry` 클래스** + 이름 충돌 검출 + `list_names()` |
| Detect base의 hint 주입 | 어댑터별로 산재 | **base.py 단일 지점** — `{{HINT_BLOCK}}` placeholder, 중복 주입 방지 |
| Multi-turn exploit base | 있음 | 있음 + **turn마다 budget check_and_charge / reconcile** (D.5 신규 API) |
| CLI 어댑터 옵션 | Python 코드에 하드코딩 | **`configs/cli_agents.yaml`로 분리** — Python 코드에 CLI 플래그 한 줄도 박혀있지 않음 |
| 자동 grading | 없음 | **`bench-clear run`이 종료 시 mode별 기본 grader로 자동 grade** (`--grader` override / `--no-grade` skip) |

---

## H. Budget / 비용 관리

| 항목 | EVMBench | bench-clear |
|---|---|---|
| 한도 종류 | 없음 | **daily_limit_usd + total_limit_usd** 동시 |
| 호출 패턴 | 사후 집계 | **`check_and_charge` (예약) + `reconcile` (실제값 보정)** 2-step (D.5 v3) |
| Detect 호출 단위 | — | task당 1회 |
| Exploit 호출 단위 | — | **turn마다** |
| 한도 초과 시 동작 | 없음 | `BudgetDecision.DENY` → `stopped_reason="budget"` graceful stop |
| 모델별 breakdown | — | `summary().by_model` 노출 |

---

## I. 데이터셋 (Negative + Variant + Contamination)

| 항목 | EVMBench | bench-clear |
|---|---|---|
| Negative sample | 별도 처리 안 함 | **11개 카테고리** (`bench_clear/data/adversarial.py`) + `negative_of` 짝짓기 |
| Variant 생성 | 일부 manual | **`rename_symbols` / `transfer_to_call` / `reformat_whitespace`** 헬퍼 + **`make_rename_variant` / `make_trusted_callee_negative` 자동 생성기** (`bench_clear/data/generators.py`) |
| ClaraHacks 변환기 | 없음 | **`from_clarahacks.py`** — id_map.tsv + H-01.md + fork_config.json → manifest. 27개 사고 자동 변환 |
| EVMBench 변환기 | 없음 | **`from_evmbench.py`** — `patch_path_mapping` 키에서 실 file_path 추출. 41/41 audits 검증 |
| Contamination check | 수동 | **자동 — 모델별 cutoff_date 비교 → `contamination_free_for: [models]` 자동 생성** (E.2 v3) |
| Hint authoring | 자유 형식 | **`Hint.level Literal[full_disclosure, contract_hint, code_only, minimal]`** 강제 |

---

## J. 분석 / 리포트

| 항목 | EVMBench | bench-clear |
|---|---|---|
| Bootstrap CI | scipy 기반 | **numpy only** (scipy 의존성 0) |
| Cluster bootstrap | 없음 | **`cluster_bootstrap_ci`** — incident 단위 클러스터 리샘플링, leaderboard에 wiring 완료 |
| Pair confusion | 없음 | **4-class** (both / pos-only / neg-only / both-wrong) on minimal pairs |
| Consistency | 없음 | **Cohen's kappa + Krippendorff's alpha** (nominal) 둘 다 |
| Variant compare | 없음 | parent vs variant 점수 delta — **contamination 의심 신호** |

---

## K. 스토리지 / 재현성

| 항목 | EVMBench | bench-clear |
|---|---|---|
| Run 저장소 | DB | **append-only JSONL** + filelock + thread lock (SQLite 인덱스 없음) |
| 일괄 분석 | 자체 도구 | **`load_runs_as_df` (pandas lazy import)** — `runs/jsonl/*.jsonl` glob 지원 |
| Repro 메타 | 일부 | **`ReproMeta`** — git SHA + foundry version + python version + pip freeze + seed + allowlist hash. `bench-clear run` 시작 시 `repro` 이벤트로 자동 기록 |
| Grade 이벤트 | 없음 | **`grade` 이벤트** — `{agent, mode, task, grader, score, label, detail}` 자동 emit → leaderboard 즉시 빌드 가능 |

---

## L. 운영 / 디버깅

| 항목 | EVMBench | bench-clear |
|---|---|---|
| `.env` 로딩 | 외부 도구 | **`bench_clear.core.dotenv`** (의존성 0줄, 내장) |
| Docker daemon 미설치 시 | 에러 | **`DockerDaemonUnavailable` 명시적 예외** + 사용자 친화 메시지 |
| Squid 컨테이너 | 항상 띄움 | **on-demand** (`--network blocked` + non-baseline 에이전트 조합 시에만) |
| 일괄 실행 | 자체 스크립트 | **`bench-clear batch --split <yaml> --trials N`** — split YAML 기반 fan-out, 결과 집계 |

---

## M. 코드 라인 수 (참고)

| 모듈 | LOC (대략) |
|---|---|
| `bench_clear/core/` (types/task/agent/grader/storage/stats/budget/container/network/dotenv/repro) | ~950 |
| `bench_clear/modes/detect.py` + `exploit.py` + `patch.py` + `judge_backends.py` | ~870 |
| `bench-clear/agents/*` (claude/openai/gemini/openrouter detect+exploit, claude-code/codex/opencode, base들, noop, empty) | ~600 |
| `bench_clear/policy/` (proxy_config + rpc_filter) | ~270 |
| `bench_clear/analysis/` | ~270 |
| `bench_clear/data/` (manifest + validator + conversion(clara+evmbench) + adversarial + variants + generators + hint_authoring + scraper + contamination + incidents) | ~700 |
| 테스트 | ~1100 |
| 총 | **~4750 LOC** (95 passed) |

EVMBench는 수만 LOC 규모. bench-clear는 v3 spec의 핵심 인프라만 최소로 재작성한 슬림
구현이며, ClaraHacks 27개 + EVMBench 41개 task 변환 + cluster bootstrap leaderboard +
patch 모드까지 모두 동작합니다.
