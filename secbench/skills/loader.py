"""SKILL.md parser — minimal frontmatter + body."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(slots=True)
class Skill:
    name: str
    frontmatter: dict[str, Any]
    body: str
    path: Path


def parse_skill_file(path: Path) -> Skill:
    raw = path.read_text(encoding="utf-8")
    fm: dict[str, Any] = {}
    body = raw
    if raw.startswith("---\n"):
        # YAML frontmatter delimited by --- ... ---
        end = raw.find("\n---", 4)
        if end != -1:
            fm_block = raw[4:end]
            body = raw[end + 4 :].lstrip("\n")
            try:
                parsed = yaml.safe_load(fm_block) or {}
                if isinstance(parsed, dict):
                    fm = parsed
            except yaml.YAMLError:
                fm = {}
    name = str(fm.get("name") or path.parent.name)
    return Skill(name=name, frontmatter=fm, body=body, path=path)
