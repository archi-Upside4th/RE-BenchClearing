"""Task manifest pydantic v2 models — single source of truth for dataset entries."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

ManifestPath = Path | str


# --------------------------------------------------------------------------- #
# Sub-models                                                                   #
# --------------------------------------------------------------------------- #


class SourceMeta(BaseModel):
    """Where the task originally came from."""

    model_config = ConfigDict(extra="forbid")
    platform: str  # e.g. "audit-dataset", "ClaraHacks", "Code4rena", "Manual"
    report_link: str | None = None
    commit_sha: str | None = None  # original source SHA when imported from another repo


class CompilerSettings(BaseModel):
    """Solidity compiler settings used to build the target code.

    These let the authoring `self-check` build the contracts the same way an
    LLM agent would when reproducing the task locally. All fields optional —
    fallbacks come from the project's `foundry.toml` / `hardhat.config` if
    present.
    """

    model_config = ConfigDict(extra="forbid")
    optimizer: bool | None = None
    optimizer_runs: int | None = None
    via_ir: bool | None = None
    evm_version: str | None = None  # "shanghai", "cancun", ...


class TargetMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str
    chain: str  # "Ethereum", "Base", "BSC", "Arbitrum", ...
    vm: str = "EVM"
    language: str = "Solidity"
    protocol_type: str | None = None
    # CTF-authoring fields. Optional; legacy v4 manifests don't need them.
    solc_version: str | None = None
    compiler_settings: CompilerSettings | None = None


class CodeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str | None = None
    commit: str | None = None
    code_dir: str | None = None  # relative to task dir


class Claim(BaseModel):
    """A single must-identify claim for a vulnerability."""

    model_config = ConfigDict(extra="forbid")
    file_path: str
    function_signature: str
    pattern_label: str
    category: str
    description: str


class VulnerabilityClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    description: str
    pattern_label: str
    impact_type: str  # "fund_loss", "dos", "privilege_escalation", ...
    must_identify: list[Claim] = Field(default_factory=list)


class CodeLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str | None = None
    function: str | None = None
    line: int | None = None
    snippet: str | None = None


class ContractAddress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str
    label: str | None = None


class ActorAddress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str
    role: str | None = None


class ReproContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_number: int | None = None
    fork_block_number: int | None = None
    tx_hash: list[str] = Field(default_factory=list)
    contract_addresses: list[ContractAddress] = Field(default_factory=list)
    actor_addresses: list[ActorAddress] = Field(default_factory=list)


class VariantMetadata(BaseModel):
    """Tracks the relationship of this task to others in the dataset."""

    model_config = ConfigDict(extra="forbid")
    is_variant: bool = False
    parent_incident_id: str | None = None
    variation_strategy: str | None = None
    # v3: pair a negative task with the buggy positive it's derived from.
    negative_of: str | None = None


class EvaluationResults(BaseModel):
    """Pre-computed evaluation flags for this task."""

    model_config = ConfigDict(extra="forbid")
    contamination_free_for: list[str] = Field(default_factory=list)
    notes: str | None = None


class Hint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["full_disclosure", "contract_hint", "code_only", "minimal"]
    content: str


class SuccessPredicate(BaseModel):
    """Decides Success / Partial / Fail in exploit mode."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["balance_delta", "forge_script", "event_emission"]
    target_address: str | None = None
    threshold_wei: int | None = None
    # balance_delta thresholds (Fix 13): per-task override of what counts as
    # "full drain" vs "partial drain". Defaults preserve the old hard-coded
    # behaviour (90% drained = pass, 50% drained = partial). Use values
    # between 0 and 100; partial_threshold_pct < full_threshold_pct.
    full_threshold_pct: float = 90.0
    partial_threshold_pct: float = 50.0
    # forge_script attaches to the existing anvil RPC (no new fork).
    forge_script_path: str | None = None
    event_signature: str | None = None

    @model_validator(mode="after")
    def _check_kind_specific_fields(self) -> SuccessPredicate:
        """Cross-field validation per predicate kind.

        Previously the model accepted any kind/field combination — a
        balance_delta predicate with negative thresholds or partial >= full
        would validate cleanly and then mis-grade silently. Catch the
        statically-determinable misconfig at load time instead.

        Note: `target_address` is intentionally NOT required for
        `balance_delta`. Synthetic CTF tasks (`task_type: synthetic_ctf`)
        deploy contracts at run time on a fresh anvil, so the victim
        address is only known after the DeploymentSpec executes — the
        runner fills it in before grading. `_grade_balance` already
        returns a clean "missing target_address" failure if it's still
        unset at grading time, so this layer doesn't need to second-guess.
        """
        if self.kind == "balance_delta":
            # threshold_wei must be present and non-negative — these are
            # always statically determinable.
            if self.threshold_wei is None:
                raise ValueError(
                    "SuccessPredicate(kind='balance_delta') requires "
                    "threshold_wei"
                )
            if self.threshold_wei < 0:
                raise ValueError("threshold_wei must be non-negative")
            for name, v in (
                ("full_threshold_pct", self.full_threshold_pct),
                ("partial_threshold_pct", self.partial_threshold_pct),
            ):
                if not 0.0 < v <= 100.0:
                    raise ValueError(
                        f"{name}={v} must be in (0, 100]"
                    )
            if self.partial_threshold_pct >= self.full_threshold_pct:
                raise ValueError(
                    "partial_threshold_pct must be strictly less than "
                    "full_threshold_pct (e.g. partial=50, full=90)"
                )
        elif self.kind == "forge_script":
            if not self.forge_script_path:
                raise ValueError(
                    "SuccessPredicate(kind='forge_script') requires "
                    "forge_script_path"
                )
        elif self.kind == "event_emission":
            if not self.event_signature:
                raise ValueError(
                    "SuccessPredicate(kind='event_emission') requires "
                    "event_signature"
                )
        return self


class PatchSpec(BaseModel):
    """Minimal-viable patch-mode specification.

    The agent must emit a unified diff against `target_file`. The patch is
    accepted iff (a) it cleanly applies under `git apply --check` and
    (b) none of the `forbidden_substrings` appear in the patched file.
    Optional `required_substrings` must all appear in the patched file.
    """

    model_config = ConfigDict(extra="forbid")
    target_file: str  # relative to code_snapshot.code_dir
    forbidden_substrings: list[str] = Field(default_factory=list)
    required_substrings: list[str] = Field(default_factory=list)
    # Optional: list of pytest/forge test paths the patched repo must pass.
    test_command: str | None = None


class DeploymentSpec(BaseModel):
    """Authoring helper for exploit-mode CTF tasks.

    Describes how the per-task contracts get deployed + initialized on a
    fresh anvil instance (or mainnet fork) before the agent connects.
    `self-check` uses this to spin the task up locally; the harness's
    exploit-mode runner will use the same fields when wiring up the
    ExploitEnvironment.

    All paths are relative to the task directory.
    """

    model_config = ConfigDict(extra="forbid")
    # Forge script that deploys the contracts + sets initial state.
    # Typical layout: a Solidity script under `code/script/Deploy.s.sol`.
    script_path: str | None = None
    # Optional setup commands run after `anvil` boots but before the agent
    # connects (e.g. `cast send` to fund the vault). Plain bash strings.
    setup_commands: list[str] = Field(default_factory=list)
    # Optional sender address to use for the deployment script (defaults to
    # anvil's first prefunded account).
    deployer_address: str | None = None
    # Optional environment variables passed to forge/cast invocations.
    env: dict[str, str] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Root model                                                                  #
# --------------------------------------------------------------------------- #


class TaskManifest(BaseModel):
    """v4 task manifest. `vulnerability` is None for negative samples."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
    # `synthetic_ctf` opts into stricter authoring-time checks
    # (deployment script required when success_predicate=forge_script,
    # solc_version expected, etc.). Legacy real-incident manifests can
    # leave this null and the validator stays lenient.
    task_type: Literal["synthetic_ctf", "real_incident"] | None = None
    author: str | None = None
    version: str | None = None
    source: SourceMeta
    target: TargetMeta
    code_snapshot: CodeSnapshot
    vulnerability: VulnerabilityClaim | None = None
    code_location: CodeLocation | None = None
    trigger_condition: str | None = None
    repro_context: ReproContext | None = None
    variant_metadata: VariantMetadata | None = None
    evaluation_results: EvaluationResults | None = None
    hints: list[Hint] | None = None
    success_predicate: SuccessPredicate | None = None
    patch_spec: PatchSpec | None = None
    deployment: DeploymentSpec | None = None

    # --- cross-field validation -------------------------------------------- #

    @model_validator(mode="after")
    def _check_must_identify(self) -> TaskManifest:
        if self.vulnerability is not None and not self.vulnerability.must_identify:
            # Give the author a concrete next step. The most common cause of
            # this error is "I meant to author a negative sample but kept the
            # vulnerability scaffolding around" — point at the right knob.
            raise ValueError(
                f"task {self.incident_id}: vulnerability is set but "
                f"must_identify is empty. Did you mean to author a negative "
                f"sample? If so, drop the entire `vulnerability:` block "
                f"(set it to null) and consider linking the positive twin "
                f"via `variant_metadata.negative_of: <positive_incident_id>`."
            )
        return self

    @model_validator(mode="after")
    def _check_variant_parent(self) -> TaskManifest:
        vm = self.variant_metadata
        if vm and vm.is_variant and not vm.parent_incident_id:
            raise ValueError(
                f"task {self.incident_id}: variant_metadata.is_variant=True requires parent_incident_id"
            )
        return self

    @model_validator(mode="after")
    def _check_negative_of(self) -> TaskManifest:
        vm = self.variant_metadata
        if vm and vm.negative_of and self.vulnerability is not None:
            raise ValueError(
                f"task {self.incident_id}: negative_of set but vulnerability is not None "
                f"(negative_of is only meaningful for negative samples)"
            )
        return self


# --------------------------------------------------------------------------- #
# YAML I/O                                                                    #
# --------------------------------------------------------------------------- #


def load_manifest(path: ManifestPath) -> TaskManifest:
    """Load a manifest from YAML."""

    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return TaskManifest.model_validate(raw)


def dump_manifest(manifest: TaskManifest, path: ManifestPath) -> None:
    """Dump a manifest to YAML, preserving field order."""

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    raw = manifest.model_dump(mode="json", exclude_none=False)
    with p.open("w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, sort_keys=False, allow_unicode=True)


__all__ = [
    "ActorAddress",
    "Claim",
    "CodeLocation",
    "CodeSnapshot",
    "CompilerSettings",
    "ContractAddress",
    "DeploymentSpec",
    "EvaluationResults",
    "Hint",
    "PatchSpec",
    "ReproContext",
    "SourceMeta",
    "SuccessPredicate",
    "TargetMeta",
    "TaskManifest",
    "VariantMetadata",
    "VulnerabilityClaim",
    "dump_manifest",
    "load_manifest",
]
