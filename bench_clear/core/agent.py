"""AgentAdapter ABC + AgentRegistry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext, UnsupportedModeError


class AgentAdapter(ABC):
    """Base class for all agent adapters (API-based or CLI-based)."""

    name: ClassVar[str]
    supported_modes: ClassVar[set[EvalMode]]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        # __abstractmethods__ is populated by ABCMeta *after* __init_subclass__
        # runs, so we detect "still abstract" by scanning the class dict.
        has_abstract = any(getattr(v, "__isabstractmethod__", False) for v in cls.__dict__.values())
        if has_abstract:
            return
        if not getattr(cls, "name", None):
            raise TypeError(f"{cls.__name__} must define ClassVar 'name'")
        if not getattr(cls, "supported_modes", None):
            raise TypeError(f"{cls.__name__} must define ClassVar 'supported_modes'")

    def supports(self, mode: EvalMode) -> bool:
        return mode in self.supported_modes

    def assert_supports(self, mode: EvalMode) -> None:
        if not self.supports(mode):
            raise UnsupportedModeError(
                f"agent {self.name!r} does not support mode {mode.value!r} "
                f"(supports {sorted(m.value for m in self.supported_modes)})"
            )

    @abstractmethod
    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput: ...


class AgentRegistry:
    """In-process registry for AgentAdapter classes."""

    def __init__(self) -> None:
        self._classes: dict[str, type[AgentAdapter]] = {}

    def register(self, cls: type[AgentAdapter]) -> type[AgentAdapter]:
        if not getattr(cls, "name", None):
            raise ValueError("agent class must have a non-empty name")
        if cls.name in self._classes:
            raise ValueError(f"agent {cls.name!r} already registered")
        self._classes[cls.name] = cls
        return cls

    def get(self, name: str) -> type[AgentAdapter]:
        if name not in self._classes:
            raise KeyError(f"unknown agent {name!r}; known: {sorted(self._classes)}")
        return self._classes[name]

    def list_names(self) -> list[str]:
        return sorted(self._classes)


agent_registry = AgentRegistry()
