"""Skill registry — scans the configured skills directory for SKILL.md files."""

from __future__ import annotations

from pathlib import Path

from secbench.skills.loader import Skill, parse_skill_file


class UnknownSkillError(KeyError):
    pass


_DEFAULT_DIR = Path("skills")


class SkillRegistry:
    def __init__(self, skills_dir: Path | str | None = None) -> None:
        self.dir = Path(skills_dir) if skills_dir else _DEFAULT_DIR
        self._cache: dict[str, Skill] | None = None

    def _scan(self) -> dict[str, Skill]:
        if not self.dir.exists():
            return {}
        out: dict[str, Skill] = {}
        for p in sorted(self.dir.glob("*/SKILL.md")):
            sk = parse_skill_file(p)
            out[sk.name] = sk
        return out

    def all(self) -> dict[str, Skill]:
        if self._cache is None:
            self._cache = self._scan()
        return self._cache

    def get(self, name: str) -> Skill:
        skills = self.all()
        if name not in skills:
            raise UnknownSkillError(f"unknown skill {name!r}; known: {sorted(skills)}")
        return skills[name]

    def list_names(self) -> list[str]:
        return sorted(self.all())

    def reload(self) -> None:
        self._cache = None


skill_registry = SkillRegistry()
