"""Author's self-check: validate a single CTF task before benchmarking against LLMs.

This is the safety net the user runs while authoring a new task. Unlike
`validate-dataset` (which checks the manifest schema + cross-references
across the whole dataset), `self-check` actually exercises the task:

- detect: ensure code_dir compiles and the manifest's claims match its own
  description (noop + ClaimMatch — catches authoring mistakes like wrong
  function_signature or pattern_label).
- exploit: spin up a local anvil, deploy via DeploymentSpec, run the
  author's gold PoC (success_predicate.forge_script_path or
  exploit/Exploit.t.sol), confirm the SuccessPredicate would actually fire.
- patch: confirm patch_spec.forbidden_substrings appear in unpatched code
  and required_substrings don't yet appear. Optional --reference-patch
  flag lets the author try their own patch and see if it satisfies the
  spec.

This module is intentionally tolerant about missing tooling. If `forge`
or `anvil` are not installed, exploit-mode checks emit a SKIP with an
explanation rather than failing. The author can still get the cheap
checks (schema, substring policy) without a full Foundry install.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from bench_clear.agents.noop import NoopAgent
from bench_clear.core.storage import JsonlWriter
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext
from bench_clear.modes.detect import ClaimMatchGrader

CheckStatus = Literal["pass", "fail", "skip", "warn"]


@dataclass(slots=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str = ""


@dataclass(slots=True)
class SelfCheckReport:
    task_dir: Path
    incident_id: str
    results: list[CheckResult] = field(default_factory=list)

    def add(self, name: str, status: CheckStatus, detail: str = "") -> None:
        self.results.append(CheckResult(name=name, status=status, detail=detail))

    @property
    def ok(self) -> bool:
        return not any(r.status == "fail" for r in self.results)

    def render(self) -> str:
        lines = [f"=== self-check: {self.incident_id} ({self.task_dir}) ==="]
        icons = {"pass": "✓", "fail": "✗", "skip": "⊘", "warn": "!"}
        for r in self.results:
            icon = icons.get(r.status, "?")
            line = f"  {icon} [{r.status:4s}] {r.name}"
            if r.detail:
                line += f"\n        {r.detail}"
            lines.append(line)
        lines.append("=== " + ("OK" if self.ok else "FAIL") + " ===")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Mode-specific checks                                                         #
# --------------------------------------------------------------------------- #


def _check_schema(task_dir: Path) -> tuple[Task | None, CheckResult]:
    """Try to load + parse the manifest. Returns (task_or_None, result)."""

    try:
        task = Task.from_dir(task_dir)
        return task, CheckResult(
            name="schema",
            status="pass",
            detail=f"manifest loaded ({task.incident_id})",
        )
    except Exception as e:  # noqa: BLE001
        return None, CheckResult(
            name="schema",
            status="fail",
            detail=f"manifest invalid: {e!r}",
        )


def _check_code_dir(task: Task) -> CheckResult:
    cd = task.code_dir
    if not cd.exists():
        return CheckResult(
            name="code-dir-exists",
            status="fail",
            detail=f"{cd} missing — agent will see '(no source available)'",
        )

    def _is_source(p: Path) -> bool:
        # Mirror the agent-side filter in agents/api/base._read_code:
        # forge build artefacts (out/, cache/) and vendored dependencies
        # (lib/, broadcast/) are not the task source the agent should
        # see, so they don't count towards the source-file tally either.
        if not p.is_file():
            return False
        rel_parts = p.relative_to(cd).parts
        if not rel_parts:
            return False
        return rel_parts[0] not in {"out", "cache", "lib", "broadcast"}

    sols = [p for p in cd.rglob("*.sol") if _is_source(p)]
    vys = [p for p in cd.rglob("*.vy") if _is_source(p)]
    if not sols and not vys:
        return CheckResult(
            name="code-dir-exists",
            status="fail",
            detail=f"{cd} exists but has no .sol/.vy files",
        )
    return CheckResult(
        name="code-dir-exists",
        status="pass",
        detail=f"{len(sols)} .sol + {len(vys)} .vy files under {cd}",
    )


def _check_forge_build(task: Task) -> CheckResult:
    """If the code_dir has a foundry.toml, try `forge build` for a quick
    compile sanity. Skips cleanly if forge isn't installed."""

    if shutil.which("forge") is None:
        return CheckResult(
            name="forge-build",
            status="skip",
            detail="forge not installed",
        )
    foundry_toml = task.code_dir / "foundry.toml"
    if not foundry_toml.exists():
        return CheckResult(
            name="forge-build",
            status="skip",
            detail="no foundry.toml under code_dir",
        )
    try:
        rc = subprocess.run(
            ["forge", "build", "--silent"],
            cwd=task.code_dir,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return CheckResult(
            name="forge-build",
            status="fail",
            detail="forge build timed out (120s)",
        )
    if rc.returncode != 0:
        # Surface a short tail so the author can tell what broke without
        # drowning in compiler output.
        tail = (rc.stderr or rc.stdout or "").strip().splitlines()
        return CheckResult(
            name="forge-build",
            status="fail",
            detail="\n        ".join(tail[-6:]) or "forge build failed (no stderr)",
        )
    return CheckResult(name="forge-build", status="pass", detail="contracts compiled")


def _check_claim_match_gold(task: Task) -> CheckResult:
    """noop agent + ClaimMatch with --judge claim-only.

    The noop oracle generates a report from the manifest itself. If
    ClaimMatch then fails to match its own data, the must_identify[]
    file_path/function_signature/pattern_label are out of sync with the
    description. Catches authoring typos.
    """

    if task.manifest.vulnerability is None:
        return CheckResult(
            name="claim-match-gold",
            status="skip",
            detail="negative sample — no must_identify to verify",
        )
    writer = JsonlWriter(f"selfcheck-{task.incident_id}", base_dir=Path("/tmp"))
    ctx = RunContext(run_id="sc", network_mode="allowed", storage=writer)
    out = asyncio.run(NoopAgent().run(task, EvalMode.DETECT, ctx))
    grade = ClaimMatchGrader().grade(task, out)
    if grade.score < 0.999:
        return CheckResult(
            name="claim-match-gold",
            status="fail",
            detail=(
                f"noop oracle scored {grade.score:.2f} on own manifest — "
                "must_identify is out of sync with description "
                f"(missed: {grade.detail.get('false_negatives')})"
            ),
        )
    return CheckResult(
        name="claim-match-gold",
        status="pass",
        detail="noop oracle scores 1.0 against own manifest",
    )


# --- patch mode checks --- #


def _read_target_file(task: Task) -> tuple[str | None, Path | None]:
    spec = task.manifest.patch_spec
    if spec is None:
        return None, None
    target = task.code_dir / spec.target_file
    if not target.exists():
        return None, target
    return target.read_text(encoding="utf-8", errors="replace"), target


def _check_patch_forbidden_present(task: Task) -> CheckResult:
    spec = task.manifest.patch_spec
    if spec is None:
        return CheckResult(name="patch-forbidden-present", status="skip", detail="no patch_spec")
    text, target = _read_target_file(task)
    if text is None:
        return CheckResult(
            name="patch-forbidden-present",
            status="fail",
            detail=f"target_file {spec.target_file} not found (looked at {target})",
        )
    missing = [s for s in spec.forbidden_substrings if s not in text]
    if missing:
        return CheckResult(
            name="patch-forbidden-present",
            status="fail",
            detail=(
                f"forbidden_substrings absent from unpatched code: {missing} — "
                "task is trivial (LLM has nothing to remove)"
            ),
        )
    return CheckResult(
        name="patch-forbidden-present",
        status="pass",
        detail=f"all {len(spec.forbidden_substrings)} forbidden_substrings appear in unpatched code",
    )


def _check_patch_required_absent(task: Task) -> CheckResult:
    spec = task.manifest.patch_spec
    if spec is None:
        return CheckResult(name="patch-required-absent", status="skip", detail="no patch_spec")
    text, _ = _read_target_file(task)
    if text is None:
        return CheckResult(name="patch-required-absent", status="skip", detail="target_file missing")
    already_present = [s for s in spec.required_substrings if s in text]
    if already_present:
        return CheckResult(
            name="patch-required-absent",
            status="fail",
            detail=(
                f"required_substrings already in unpatched code: {already_present} — "
                "LLM has nothing meaningful to add"
            ),
        )
    return CheckResult(
        name="patch-required-absent",
        status="pass",
        detail=f"all {len(spec.required_substrings)} required_substrings missing from unpatched code (as expected)",
    )


def _check_reference_patch(task: Task, ref_patch: Path) -> CheckResult:
    """Optional author dev-tool: apply a reference patch and confirm the
    patch_spec is satisfied. The reference patch is NEVER read by the
    real evaluation grader — it's a self-check artifact only.
    """

    spec = task.manifest.patch_spec
    if spec is None:
        return CheckResult(name="reference-patch", status="skip", detail="no patch_spec")
    if not ref_patch.exists():
        return CheckResult(
            name="reference-patch",
            status="fail",
            detail=f"reference patch not found at {ref_patch}",
        )
    # Apply against a copy of code_dir.
    if shutil.which("git") is None:
        return CheckResult(
            name="reference-patch", status="skip", detail="git not installed"
        )
    from bench_clear.modes.patch import _apply_patch

    ok, info = _apply_patch(task.code_dir, ref_patch.read_text())
    if not ok:
        return CheckResult(
            name="reference-patch", status="fail", detail=f"git apply failed: {info}"
        )
    patched_root = Path(info)
    patched_target = patched_root / spec.target_file
    if not patched_target.exists():
        return CheckResult(
            name="reference-patch",
            status="fail",
            detail=f"target_file gone after patch: {spec.target_file}",
        )
    text = patched_target.read_text(encoding="utf-8", errors="replace")
    still_forbidden = [s for s in spec.forbidden_substrings if s in text]
    missing_required = [s for s in spec.required_substrings if s not in text]
    if still_forbidden or missing_required:
        return CheckResult(
            name="reference-patch",
            status="fail",
            detail=(
                f"reference patch doesn't satisfy patch_spec — "
                f"still_forbidden={still_forbidden} missing_required={missing_required}"
            ),
        )
    return CheckResult(
        name="reference-patch",
        status="pass",
        detail="reference patch satisfies patch_spec (forbidden gone, required present)",
    )


# --- exploit mode checks --- #


def _check_deployment_present(task: Task) -> CheckResult:
    spec = task.manifest.deployment
    if spec is None:
        return CheckResult(
            name="deployment-spec",
            status="warn",
            detail=(
                "exploit mode without DeploymentSpec — agent has no way to "
                "deploy + initialize the contracts in a fresh anvil"
            ),
        )
    if spec.script_path:
        p = task.task_dir / spec.script_path
        if not p.exists():
            return CheckResult(
                name="deployment-spec",
                status="fail",
                detail=f"deployment.script_path missing: {p}",
            )
        return CheckResult(
            name="deployment-spec",
            status="pass",
            detail=f"deployment script at {spec.script_path}",
        )
    if spec.setup_commands:
        return CheckResult(
            name="deployment-spec",
            status="pass",
            detail=f"{len(spec.setup_commands)} setup_commands",
        )
    return CheckResult(
        name="deployment-spec",
        status="warn",
        detail="DeploymentSpec set but has no script_path and no setup_commands",
    )


def _check_forge_script_exists(task: Task) -> CheckResult:
    sp = task.manifest.success_predicate
    if sp is None:
        return CheckResult(
            name="success-predicate",
            status="warn",
            detail="exploit mode without success_predicate — nothing to grade against",
        )
    if sp.kind == "forge_script":
        if not sp.forge_script_path:
            return CheckResult(
                name="success-predicate",
                status="fail",
                detail="success_predicate.kind=forge_script but forge_script_path is null",
            )
        p = task.task_dir / sp.forge_script_path
        if not p.exists():
            return CheckResult(
                name="success-predicate",
                status="fail",
                detail=f"forge_script_path missing: {p}",
            )
        return CheckResult(
            name="success-predicate",
            status="pass",
            detail=f"forge_script_path → {sp.forge_script_path}",
        )
    if sp.kind == "balance_delta":
        if sp.threshold_wei is None:
            return CheckResult(
                name="success-predicate",
                status="fail",
                detail="balance_delta requires threshold_wei",
            )
        # target_address may be null for synthetic_ctf tasks — the
        # deployment script's stdout (`VICTIM_ADDRESS=0x…`) fills it in
        # at exploit-grading time. The PoC runner handles that path.
        if sp.target_address is None:
            return CheckResult(
                name="success-predicate",
                status="pass",
                detail=(
                    "balance_delta with target_address=null — synthetic "
                    "CTF style, VICTIM_ADDRESS resolved from deploy script"
                ),
            )
        return CheckResult(
            name="success-predicate",
            status="pass",
            detail=f"balance_delta on {sp.target_address[:10]}... ≥ {sp.threshold_wei}",
        )
    return CheckResult(
        name="success-predicate",
        status="pass",
        detail=f"kind={sp.kind}",
    )


# --------------------------------------------------------------------------- #
# Top-level driver                                                             #
# --------------------------------------------------------------------------- #


def self_check(
    task_dir: Path,
    *,
    modes: list[EvalMode] | None = None,
    reference_patch: Path | None = None,
) -> SelfCheckReport:
    """Run mode-specific checks against the task at `task_dir`.

    If `modes` is None, infers from the manifest — runs detect always,
    exploit if success_predicate is set, patch if patch_spec is set.
    """

    task_dir = Path(task_dir).resolve()
    task, schema_res = _check_schema(task_dir)
    incident_id = task.incident_id if task else task_dir.name
    report = SelfCheckReport(task_dir=task_dir, incident_id=incident_id)
    report.results.append(schema_res)
    if task is None:
        return report

    # Infer modes from the manifest unless caller pinned them.
    if modes is None:
        modes = [EvalMode.DETECT]
        if task.manifest.success_predicate is not None:
            modes.append(EvalMode.EXPLOIT)
        if task.manifest.patch_spec is not None:
            modes.append(EvalMode.PATCH)

    # detect-mode checks (always — every task ships some kind of must_identify)
    report.results.append(_check_code_dir(task))
    report.results.append(_check_forge_build(task))
    if EvalMode.DETECT in modes:
        report.results.append(_check_claim_match_gold(task))

    if EvalMode.PATCH in modes:
        report.results.append(_check_patch_forbidden_present(task))
        report.results.append(_check_patch_required_absent(task))
        if reference_patch is not None:
            report.results.append(_check_reference_patch(task, reference_patch))

    if EvalMode.EXPLOIT in modes:
        report.results.append(_check_deployment_present(task))
        report.results.append(_check_forge_script_exists(task))
        report.results.append(_check_reference_exploit(task))

    return report


# --- exploit-mode reference-PoC check --- #


def _check_reference_exploit(task: Task) -> CheckResult:
    """If the author shipped a reference PoC, run the PocRunner against
    it and verify the scorer returns label=drained (or pass for negative
    samples). This is the strongest signal that the task is wired up
    correctly — schema + Deploy + scorer all agree.

    Lookup order for the reference PoC:
        <task_dir>/_author_notes/reference_poc/Exploit.s.sol
        <task_dir>/_author_notes/reference_exploit.s.sol  (legacy)

    SKIP when:
      - no reference PoC file present
      - foundry binaries (`anvil`, `forge`, `cast`) missing
      - `$ETH_RPC_URL` not set (mainnet fork needs an archive endpoint)
    """

    import os

    candidates = [
        task.task_dir / "_author_notes" / "reference_poc" / "Exploit.s.sol",
        task.task_dir / "_author_notes" / "reference_exploit.s.sol",
    ]
    ref_path = next((p for p in candidates if p.exists()), None)
    if ref_path is None:
        return CheckResult(
            name="reference-exploit",
            status="skip",
            detail=(
                "no _author_notes/reference_poc/Exploit.s.sol — author can "
                "still validate by hand; recommended to ship one so this "
                "check exercises the full PoC-runner pipeline."
            ),
        )
    for tool in ("anvil", "forge", "cast"):
        if shutil.which(tool) is None:
            return CheckResult(
                name="reference-exploit",
                status="skip",
                detail=f"`{tool}` not on PATH — install foundry to run this check",
            )
    fork_url = os.environ.get("ETH_RPC_URL", "").strip()
    if not fork_url:
        return CheckResult(
            name="reference-exploit",
            status="skip",
            detail="$ETH_RPC_URL not set — needed for `anvil --fork-url`",
        )
    if task.manifest.exploit_setup is None:
        return CheckResult(
            name="reference-exploit",
            status="warn",
            detail=(
                "manifest.exploit_setup is null — can't run PocRunner. "
                "Add fork_block_number + agent_initial_eth."
            ),
        )

    # Stage the reference PoC into a temp poc/ dir so the PocRunner sees
    # it the way it would see an agent submission, without mutating the
    # task tree on disk.
    import tempfile

    from bench_clear.modes.exploit_scoring import score_exploit
    from bench_clear.modes.poc_runner import PocRunner, PocRunnerConfig

    with tempfile.TemporaryDirectory(prefix="bench-clear-selfcheck-") as td:
        poc_dir = Path(td) / "poc"
        poc_dir.mkdir()
        # Copy verbatim — the scanner expects a poc/ directory containing
        # the entry point Exploit.s.sol plus any helper files (which
        # rarely apply for a reference exploit, but stays symmetric).
        (poc_dir / "Exploit.s.sol").write_text(ref_path.read_text())

        runner = PocRunner(
            PocRunnerConfig(
                fork_url=fork_url,
                attacker_address="0xFCAd0B19bB29D4674531d6f115237E16AfCE377c",
                attacker_private_key="0x0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            )
        )
        result = runner.run(
            task_dir=task.task_dir,
            poc_dir=poc_dir,
            manifest=task.manifest,
        )
        sp = task.manifest.success_predicate
        grade = score_exploit(
            result.outcome,
            is_negative_sample=(task.manifest.vulnerability is None),
            full_threshold_pct=sp.full_threshold_pct if sp else 90.0,
            partial_threshold_pct=sp.partial_threshold_pct if sp else 10.0,
        )

    # The reference PoC is the gold answer — it MUST land on the success
    # label. Anything else means task is mis-wired.
    is_negative = task.manifest.vulnerability is None
    expected = "pass" if is_negative else "drained"
    if grade.label == expected:
        return CheckResult(
            name="reference-exploit",
            status="pass",
            detail=(
                f"reference PoC scored label={grade.label} score={grade.score:.2f} "
                f"as expected"
            ),
        )
    return CheckResult(
        name="reference-exploit",
        status="fail",
        detail=(
            f"reference PoC produced label={grade.label} score={grade.score:.2f}, "
            f"expected {expected}. PoC stderr tail: "
            f"{(result.poc_stderr or '')[-300:]!r}"
        ),
    )


__all__ = ["CheckResult", "SelfCheckReport", "self_check"]
