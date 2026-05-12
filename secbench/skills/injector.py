"""Skill injector — composes selected skills into a single prompt block."""

from __future__ import annotations

from secbench.skills.registry import SkillRegistry, skill_registry


def inject(skill_names: list[str], *, registry: SkillRegistry | None = None) -> str:
    """Return the combined skill body for `skill_names`.

    Empty list → empty string (so callers can dump into `{{SKILL_BLOCK}}` unconditionally).
    """

    if not skill_names:
        return ""
    reg = registry or skill_registry
    chunks: list[str] = []
    for name in skill_names:
        sk = reg.get(name)
        title = sk.frontmatter.get("title") or sk.name
        chunks.append(f"## Skill: {title}\n\n{sk.body.strip()}\n")
    return "\n".join(chunks).strip()
