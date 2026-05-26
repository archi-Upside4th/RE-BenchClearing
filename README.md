# bench-clear

스마트 컨트랙트 보안 LLM 에이전트 벤치마크.

3가지 모드(detect / exploit / patch)로 같은 사고(incident)를 평가합니다.

```bash
uv sync --all-extras
uv tool install .                              # 글로벌 `bench` 명령 설치 (한 번만)

bench run --agent claude-detect --task data/tasks/<incident> --mode detect
bench show <run-id>
```

`uv tool install` 안 쓰는 경우엔 `uv run bench …` 또는 `uv run bench-clear …`도 동일하게 동작합니다.

자세한 옵션 / 환경변수 / 워크플로우는 [`How2use.md`](How2use.md).

---

## 모드

| 모드 | 입력 | 출력 | 채점 |
|---|---|---|---|
| **detect** | 소스 코드 | 취약점 리포트 | 3개 LLM(Claude·OpenAI·Gemini)이 ground truth와 매칭 비율로 0~1 점수 |
| **exploit** | 소스 + mainnet fork | `Exploit.s.sol` PoC | fresh fork에서 PoC 재실행, attacker capture 비율로 0~1 점수 |
| **patch** | 취약 코드 | unified diff | `git apply` + 금지/필수 문자열 검사 |

---

## 격리

- `--network blocked` (기본): Squid 사이드카로 외부 도메인 화이트리스트만 허용
- exploit 모드: anvil(fork) + RPC veto + Squid + agent 4-컨테이너 자동 기동, PoC는 fresh fork에서 재실행


---

## 디렉터리 구조

```
bench_clear/
├── core/
├── modes/
├── agents/api/
├── agents/cli/
├── policy/
├── data/
├── analysis/
└── cli.py

configs/
prompts/        # detect, exploit, judge_recall에 사용하는 프롬프트
docker/         # runner, squid, chain-sidecar Dockerfiles
runs/jsonl/     # run logs 저장소
reports/        # audit report 저장소
```

---

## 문서

- [`How2use.md`](How2use.md) — CLI / env / configs 레퍼런스
- [`docs/architecture.md`](docs/architecture.md) — 컨테이너·이벤트 스키마
- [`docs/adding_a_task.md`](docs/adding_a_task.md) — manifest 작성
- [`docs/adding_an_agent.md`](docs/adding_an_agent.md) — 새 agent 추가
- [`NOT_IMPLEMENTED.md`](NOT_IMPLEMENTED.md) — 미구현 카탈로그

Apache-2.0.
