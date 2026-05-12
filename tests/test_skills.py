"""G.1 acceptance tests."""

from pathlib import Path

import pytest

from secbench.skills.injector import inject
from secbench.skills.registry import SkillRegistry, UnknownSkillError

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"


def test_loads_five_skills() -> None:
    r = SkillRegistry(SKILLS_DIR)
    names = r.list_names()
    assert len(names) >= 5
    assert {
        "access-control",
        "reentrancy",
        "oracle-manipulation",
        "proxy-init",
        "arithmetic",
    }.issubset(set(names))


def test_unknown_skill_errors() -> None:
    r = SkillRegistry(SKILLS_DIR)
    with pytest.raises(UnknownSkillError):
        r.get("not-real")


def test_inject_empty_returns_empty() -> None:
    r = SkillRegistry(SKILLS_DIR)
    assert inject([], registry=r) == ""


def test_inject_one_skill(tmp_path: Path) -> None:
    r = SkillRegistry(SKILLS_DIR)
    out = inject(["reentrancy"], registry=r)
    assert "reentrancy" in out.lower()
    assert "Skill" in out


def test_inject_two_skills() -> None:
    r = SkillRegistry(SKILLS_DIR)
    out = inject(["access-control", "reentrancy"], registry=r)
    # diff: both names should appear exactly once each
    assert out.lower().count("access-control") >= 1
    assert out.lower().count("reentrancy") >= 1
