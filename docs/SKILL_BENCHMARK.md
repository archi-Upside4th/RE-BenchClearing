# Skill Benchmark — 4-셀 평가 매트릭스

> 상태: detect 모드 전용 (Phase 1). Exploit은 Phase 2까지 범위 밖.

LLM 감사 성능을 **런타임**(단순 API 호출 vs 풀 에이전트)과 **방법론**(skill 없음 vs `SKILL.md` 주입) 2×2 매트릭스로 평가한다.

## 매트릭스

|  | no skill | + SKILL.md |
|---|---|---|
| API 호출 (one-shot) | **Cell 1** LLM | **Cell 2** LLM + Skill |
| Agent 런타임 (CLI) | **Cell 3** LLM + Agent | **Cell 4** LLM + Agent + Skill |

**4셀 공통 고정 변수:**
- **동일 base 프롬프트** — `prompts/detect_prompt`. Cell 2/4만 SKILL.md를 추가 노출(2는 프롬프트 concat, 4는 파일 마운트).
- **동일 task 코드** — `code/`를 read-only 마운트, 전 셀 동일.
- **동일 judge 앙상블** — 멀티-벤더 LLM judge가 셀 무관하게 동일 채점.
- **동일 severity rubric** — `docs/EXPLOIT_MODE.md`의 severity-calibration 매트릭스 참고.

**셀별로 바뀌는 변수:**
- **런타임**: API 호출(Anthropic/OpenAI 등) vs Docker 컨테이너 내 CLI 에이전트(`claude-code`/`codex-cli`).
- **도구 접근**: 1/2는 single-turn, 3/4는 파일 읽기·서브에이전트·(egress 정책 한도 내) 네트워크.
- **감사 방법론**: 1/3은 base 프롬프트만, 2/4는 5개 외부 레포 중 하나의 SKILL.md 주입.

## 모델별 런타임 라우팅

Phase 1은 2개 모델 평가. 각 모델은 자기 벤더 CLI와 페어링(크로스-벤더 CLI는 v1 범위 밖):

| 모델 | Cell 1/2 (API) | Cell 3/4 (Agent) |
|---|---|---|
| Claude Sonnet 4.5 | `claude-detect` | `claude-code` (CLI) |
| gpt-5.5 | `openai-detect` | `codex-cli` (CLI) |

3번째 모델(Gemini/DeepSeek)은 Phase 2로 연기. 매트릭스는 모델당 1행씩 추가(곱셈 아님) — 모델마다 API 어댑터 1 + CLI 어댑터 1.

## SKILL.md 파일 목록

`bench_clear/skills/` 보관. 3개는 MIT라 attribution 헤더 붙여 레포에 직접 커밋. 2개는 제한 라이선스라 `scripts/fetch_skills.sh`로 on-demand 페치 → `_fetched/`(`.gitignore`).

| 파일 | 출처 | 라이선스 | 상태 |
|---|---|---|---|
| `pashov-solidity-auditor.md` | pashov/skills | MIT | committed |
| `uniswap-v4-security.md` | Uniswap/uniswap-ai | MIT | committed |
| `shuvonsec-web3-methodology.md` | shuvonsec/web3-bug-bounty-… | MIT | committed |
| `_fetched/openzeppelin-secure-dev.md` | OpenZeppelin/openzeppelin-skills | AGPL-3.0 | on-demand |
| `_fetched/gate-onchain.md` | gate/gate-skills | none (기본 저작권) | on-demand |

OpenZeppelin은 AGPL-3.0(SaaS 조항 copyleft), gate는 무라이선스(Berne 협약상 GitHub 공개 ≠ 재배포 권한). `fetch_skills.sh`는 라이선스 경고 후 `I ACCEPT` 입력을 요구. CI는 `SKIP_LICENSE_PROMPT=1`.

## 배선 (Wiring)

### 단일 CLI 플래그 — `--skill <path>`

`bench run --skill <path>`가 유일한 진입점. 옵셔널(Cell 1/3은 생략). 지정 시 parse 단계에서 존재 검증 후 `RunContext.skill_path`로 전달.

### Cell 2 경로 (API 어댑터)

`prompts/detect_prompt`의 `{{SKILL_BLOCK}}` placeholder를 `BaseDetectApiAgent._assemble_prompt()`가 치환:
- `skill_path is None` → 빈 문자열(트리플 개행 갭 정리)
- 설정 시 → SKILL.md 본문을 `===== AUDIT METHODOLOGY (from <filename>) =====` / `===== END … =====` 델리미터로 감쌈.

4개 API 어댑터(`claude-detect`/`openai-detect`/`gemini-detect`/`openrouter-detect`)가 base 클래스에서 상속 — 어댑터별 배선 없음.

### Cell 4 경로 (CLI 어댑터)

`skill_path` 설정 시:
1. `cli.py`가 read-only bind mount 추가: `<skill_path>` → `/workspace/skills/SKILL.md` (`network=blocked`/`allowed` 양쪽).
2. `BaseCliAgent.run()`이 `/workspace/prompt.txt`에 한 줄 지시 prepend:
   > Read /workspace/skills/SKILL.md FIRST. It contains the audit methodology you MUST follow for this task. Then proceed.

3개 CLI 어댑터(`claude-code`/`codex-cli`/`opencode`)가 base에서 상속.

### CLI 에이전트 런타임 cap

Cell 3/4 비용 폭주 방지:

| 제약 | 값 | 위치 |
|---|---|---|
| 컨테이너 타임아웃 | 1200s (20분) | `configs/cli_agents.yaml::timeout_s` |
| Claude max-turns | 30 | `docker/claude-code.Dockerfile` (claude-run.sh) |
| Codex max-turns | 없음 | 네이티브 cap 없음 → 20분 타임아웃이 유일 |

`CLAUDE_MAX_TURNS` env로 런타임 오버라이드 가능.

## 리포팅

`bench show <run-id>`가 per-run 헤더에 행 추가:

```
agent            claude-code  (gpt-5.5)
cell / skill     cell 4 (LLM + Agent + Skill)  ·  skill=pashov-solidity-auditor
mode / network   detect / blocked
```

기능 이전의 레거시 run은 `skill=—`, cell은 어댑터 이름으로 유추(cell 1 또는 3).

## 풀 매트릭스 실행

단일 task + Claude로 4셀 채우기:

```bash
TASK=variants/readonly-reentrancy-balancer
SKILL=bench_clear/skills/pashov-solidity-auditor.md

# Cell 1: LLM only
bench run --agent claude-detect --task $TASK --network allowed
# Cell 2: LLM + Skill
bench run --agent claude-detect --task $TASK --network allowed --skill $SKILL
# Cell 3: LLM + Agent (docker 필요)
bench run --agent claude-code   --task $TASK
# Cell 4: LLM + Agent + Skill
bench run --agent claude-code   --task $TASK --skill $SKILL
```

gpt-5.5는 `claude-detect`→`openai-detect`, `claude-code`→`codex-cli`로 교체. SKILL.md 5개 기준 task·모델당 12 run = 두 모델 합쳐 task당 24 run.

### Cell 3/4 사전 준비

```bash
# 1회성 (또는 claude-code.Dockerfile 수정 후):
bench build-cli-images --agent all
docker ps   # 데몬 sanity check (에러 시 OrbStack/Docker Desktop 기동)

# .env (bench가 자동 로드):
#   OPENAI_API_KEY            — openai-detect / codex-cli
#   ANTHROPIC_API_KEY         — claude-detect / claude-code (API 토큰 과금)
#   CLAUDE_CODE_OAUTH_TOKEN   — claude-code 전용 (구독 quota, Pro/Max)
#                               `claude setup-token`으로 1회 발급, sk-ant-oat-01-…
#                               둘 다 설정 시 OAuth 우선. claude-detect는 커버 안 함(API 전용).
```

## 분석 방법론 (Phase 1)

task가 20개 미만이라 통계 p-value는 계산·주장 안 함. 대신:
- **정량**: 셀별 recall 평균 + severity-calibration 평균(`bench show` + summary 표).
- **정성**: task별 케이스 스터디 — 어떤 finding이 셀마다 잡혔/놓쳤는지, skill 텍스트가 실제 추론 트레이스를 바꿨는지(3/4는 transcript가 run 아티팩트에 보임).

크로스-셀 비교는 항상 모델 + SKILL.md를 명시("cell 2 won"은 어떤 skill인지에 의존).

## 이 벤치마크가 측정하지 **않는** 것

- **동일 셀 크로스-모델 skill 전이** — Claude를 cell 4에서 돕는 skill이 gpt-5.5도 돕는지는 분리 안 함(모델 특정 상호작용 반영).
- **에이전트 런타임 비용($)** — 토큰은 run별 기록하지만 Phase 1은 finding당 비용 정규화 안 함. Cell 4가 보통 5~20배 비쌈.
- **skill 조합** — `--skill`은 단일 경로. 여러 skill concat은 가능하나(markdown은 bench-clear에 불투명) 매트릭스가 조합 폭증을 예산화하지 않음.

## 참고

- 4-셀 방법론 출처: notion "skill, agent 환경 조사 및 평가 방법" (2026-05-23~05-29).
- `prompts/detect_prompt` — `{{SKILL_BLOCK}}` placeholder 포함 canonical 프롬프트.
- `bench_clear/skills/README.md` — 커밋 skill 매니페스트.
- `scripts/fetch_skills.sh` — OZ·gate 라이선스 프롬프트 페치.
- `docs/EXPLOIT_MODE.md` — exploit 모드 아키텍처 자매 문서.
