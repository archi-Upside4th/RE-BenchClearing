"""Grader ABC + GraderRegistry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, GradeResult


class Grader(ABC):
    name: ClassVar[str]
    mode: ClassVar[EvalMode]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        has_abstract = any(getattr(v, "__isabstractmethod__", False) for v in cls.__dict__.values())
        if has_abstract:
            return
        if not getattr(cls, "name", None):
            raise TypeError(f"{cls.__name__} must define ClassVar 'name'")
        if not getattr(cls, "mode", None):
            raise TypeError(f"{cls.__name__} must define ClassVar 'mode'")

    @abstractmethod
    def grade(self, task: Task, output: AgentOutput) -> GradeResult: ...


class GraderRegistry:
    def __init__(self) -> None:
        self._classes: dict[str, type[Grader]] = {}

    def register(self, cls: type[Grader]) -> type[Grader]:
        if not getattr(cls, "name", None):
            raise ValueError("grader class must have a non-empty name")
        if cls.name in self._classes:
            raise ValueError(f"grader {cls.name!r} already registered")
        self._classes[cls.name] = cls
        return cls

    def get(self, name: str) -> type[Grader]:
        if name not in self._classes:
            raise KeyError(f"unknown grader {name!r}; known: {sorted(self._classes)}")
        return self._classes[name]

    def list_names(self) -> list[str]:
        return sorted(self._classes)


grader_registry = GraderRegistry()
