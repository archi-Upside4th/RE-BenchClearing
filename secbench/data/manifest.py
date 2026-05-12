"""Task manifest pydantic v2 models — single source of truth for dataset entries.

Loosely inspired by EVMBench `audit.py` field layout; field set is our own design (v4).
"""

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
    platform: str  # e.g. "EVMBench", "ClaraHacks", "Code4rena", "Manual"
    report_link: str | None = None
    commit_sha: str | None = None  # original source SHA when imported from another repo


class TargetMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str
    chain: str  # "Ethereum", "Base", "BSC", "Arbitrum", ...
    vm: str = "EVM"
    language: str = "Solidity"
    protocol_type: str | None = None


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
    # forge_script attaches to the existing anvil RPC (no new fork).
    forge_script_path: str | None = None
    event_signature: str | None = None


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


# --------------------------------------------------------------------------- #
# Root model                                                                  #
# --------------------------------------------------------------------------- #


class TaskManifest(BaseModel):
    """v4 task manifest. `vulnerability` is None for negative samples."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str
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

    # --- cross-field validation -------------------------------------------- #

    @model_validator(mode="after")
    def _check_must_identify(self) -> TaskManifest:
        if self.vulnerability is not None and not self.vulnerability.must_identify:
            raise ValueError(
                f"task {self.incident_id}: vulnerability is set but must_identify is empty"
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
    "ContractAddress",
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
