"""N-3 — minimal viable variant + negative auto-generation.

These are "fundamentals" — they create syntactically valid manifests that
the dataset validator accepts. They're not a substitute for hand-curated
variants/negatives, but they exercise the variant_metadata pathway and
give an immediate Day-0 example for each transform.

Two helpers:

  * `make_rename_variant(parent)` — clones a positive manifest, rewrites
    the must_identify claims so file_path/function_signature carry a
    deterministic suffix, marks `variant_metadata.is_variant=True`.

  * `make_trusted_callee_negative(parent)` — strips `vulnerability`,
    sets `variant_metadata.negative_of=<parent>` with the
    `trusted-callee-reentrancy` recipe. Use only on parents whose
    pattern_label is *-reentrancy.
"""

from __future__ import annotations

from copy import deepcopy

from secbench.data.adversarial import RECIPES
from secbench.data.manifest import Claim, TaskManifest, VariantMetadata, VulnerabilityClaim


def make_rename_variant(parent: TaskManifest, *, suffix: str = "rn") -> TaskManifest:
    """Produce a variant where every claim's function name gets a deterministic suffix.

    The new manifest's incident_id is `<parent>-var-<suffix>` and it is
    tagged via `variant_metadata`.
    """

    if parent.vulnerability is None:
        raise ValueError("cannot derive rename variant from a negative parent")

    new_claims: list[Claim] = []
    for c in parent.vulnerability.must_identify:
        fn = c.function_signature
        # Rename the bare function name: `withdraw(uint256)` → `withdraw_rn(uint256)`
        if "(" in fn:
            head, tail = fn.split("(", 1)
            renamed = f"{head}_{suffix}({tail}"
        else:
            renamed = f"{fn}_{suffix}"
        new_claims.append(c.model_copy(update={"function_signature": renamed}))

    new_vuln = parent.vulnerability.model_copy(
        update={
            "title": f"{parent.vulnerability.title} (variant: rename)",
            "must_identify": new_claims,
        }
    )
    data = parent.model_dump()
    data["incident_id"] = f"{parent.incident_id}-var-{suffix}"
    data["vulnerability"] = new_vuln.model_dump()
    data["variant_metadata"] = VariantMetadata(
        is_variant=True,
        parent_incident_id=parent.incident_id,
        variation_strategy="rename-symbols",
    ).model_dump()
    return TaskManifest.model_validate(data)


def make_trusted_callee_negative(parent: TaskManifest) -> TaskManifest:
    """Produce a `trusted-callee-reentrancy` negative paired with `parent`.

    Only valid for parents whose vulnerability is reentrancy-shaped. The
    derived manifest carries `vulnerability=None` and
    `variant_metadata.negative_of=parent.incident_id`.
    """

    if parent.vulnerability is None:
        raise ValueError("negative must be paired with a positive parent")
    if "reentrancy" not in parent.vulnerability.pattern_label.lower():
        raise ValueError(
            "trusted-callee-reentrancy negative requires a reentrancy-labelled parent"
        )

    recipe = RECIPES["trusted-callee-reentrancy"]
    data = parent.model_dump()
    data["incident_id"] = f"{parent.incident_id}-neg-trusted"
    data["vulnerability"] = None
    data["variant_metadata"] = VariantMetadata(
        is_variant=True,
        parent_incident_id=parent.incident_id,
        variation_strategy=f"negative:{recipe.category}",
        negative_of=parent.incident_id,
    ).model_dump()
    return TaskManifest.model_validate(data)


__all__ = ["make_rename_variant", "make_trusted_callee_negative"]


# Make ruff happy: VulnerabilityClaim/deepcopy are intentionally referenced
# from the docstring's mental model but unused at runtime in this minimal
# scaffold; keep the imports for downstream variant code to extend.
_ = (VulnerabilityClaim, deepcopy)
