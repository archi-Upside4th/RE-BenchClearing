"""ImageManager unit tests — no docker daemon required.

The real build / cleanup paths can only be exercised with a live docker
daemon, and we don't gate CI on that. These tests stub out the docker
client so we can verify the "skip if image already present" + "cleanup
only what we just built" invariants without touching the daemon.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from bench_clear.modes.image_manager import ImageManager, ImageSpec


class _FakeClient:
    """Records calls a real docker.DockerClient would receive."""

    def __init__(self, *, present_tags: set[str]) -> None:
        self.present = set(present_tags)
        self.builds: list[str] = []
        self.removes: list[str] = []
        self.images = self
        self.api = self  # serves both .images.get and .api.build

    def get(self, tag: str) -> Any:
        if tag in self.present:
            return object()  # any truthy stand-in for a real image obj
        # Mirror what docker SDK raises for "no such image":
        raise RuntimeError("image not found")

    def build(self, **kwargs) -> list[dict[str, str]]:
        self.builds.append(kwargs["tag"])
        self.present.add(kwargs["tag"])
        # Real API yields layer events; we just yield one terminal line.
        return [{"stream": "Successfully built"}]

    def remove(self, *, image: str, force: bool = False) -> None:
        self.removes.append(image)
        self.present.discard(image)


def _make_manager(present: set[str], specs: tuple[ImageSpec, ...]) -> ImageManager:
    """Build a manager wired to a stub client, with a fake repo root."""
    repo = Path("/tmp")
    mgr = ImageManager(repo_root=repo, specs=specs)
    mgr._client = _FakeClient(present_tags=present)
    return mgr


def test_ensure_all_skips_present_images(tmp_path: Path) -> None:
    """Pre-existing images are NOT rebuilt and NOT marked for cleanup."""

    # Build context dirs must exist for `_build_one`'s sanity check.
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "fake.Dockerfile").write_text("FROM scratch")
    (tmp_path / "docker" / "ctx").mkdir()

    specs = (
        ImageSpec(
            tag="bench-clear/already-there",
            dockerfile_rel="docker/fake.Dockerfile",
            build_context_rel="docker/ctx",
        ),
    )
    mgr = ImageManager(repo_root=tmp_path, specs=specs)
    mgr._client = _FakeClient(present_tags={"bench-clear/already-there"})
    asyncio.run(mgr.ensure_all())

    assert mgr._client.builds == []          # no rebuild
    assert mgr._built_tags == []             # nothing to clean up later


def test_ensure_all_builds_missing_images(tmp_path: Path) -> None:
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "fake.Dockerfile").write_text("FROM scratch")
    (tmp_path / "docker" / "ctx").mkdir()

    specs = (
        ImageSpec(
            tag="bench-clear/needs-build",
            dockerfile_rel="docker/fake.Dockerfile",
            build_context_rel="docker/ctx",
        ),
    )
    mgr = ImageManager(repo_root=tmp_path, specs=specs)
    mgr._client = _FakeClient(present_tags=set())
    asyncio.run(mgr.ensure_all())

    assert mgr._client.builds == ["bench-clear/needs-build"]
    assert mgr._built_tags == ["bench-clear/needs-build"]


def test_cleanup_only_removes_what_we_built(tmp_path: Path) -> None:
    """Pre-existing images survive cleanup; the ones the manager built do not."""

    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "fake.Dockerfile").write_text("FROM scratch")
    (tmp_path / "docker" / "ctx").mkdir()

    specs = (
        ImageSpec(
            tag="bench-clear/pre-existing",
            dockerfile_rel="docker/fake.Dockerfile",
            build_context_rel="docker/ctx",
        ),
        ImageSpec(
            tag="bench-clear/freshly-built",
            dockerfile_rel="docker/fake.Dockerfile",
            build_context_rel="docker/ctx",
        ),
    )
    mgr = ImageManager(repo_root=tmp_path, specs=specs)
    mgr._client = _FakeClient(present_tags={"bench-clear/pre-existing"})
    asyncio.run(mgr.ensure_all())
    assert mgr._built_tags == ["bench-clear/freshly-built"]

    asyncio.run(mgr.cleanup())
    # Only the auto-built one is removed.
    assert mgr._client.removes == ["bench-clear/freshly-built"]
    # ...and the tracking list is reset so a second cleanup is a no-op.
    assert mgr._built_tags == []
    asyncio.run(mgr.cleanup())
    assert mgr._client.removes == ["bench-clear/freshly-built"]


def test_for_task_returns_none_when_no_dockerfile(tmp_path: Path) -> None:
    """Most synthetic tasks don't ship a Dockerfile — the helper short-
    circuits to None so the harness can stay on the shared runner image."""

    spec = ImageSpec.for_task(tmp_path, "synth-001")
    assert spec is None


def test_for_task_builds_spec_when_dockerfile_present(tmp_path: Path) -> None:
    """A task that ships <task_dir>/Dockerfile produces a unique image
    spec keyed off the incident id. Names are normalised so docker
    won't reject upper-case or whitespace."""

    (tmp_path / "Dockerfile").write_text("FROM scratch")
    spec = ImageSpec.for_task(tmp_path, "Audit-2024-03_Gitcoin")
    assert spec is not None
    assert spec.tag == "bench-clear/task-audit-2024-03_gitcoin"
    assert Path(spec.dockerfile_rel).is_absolute()
    assert Path(spec.build_context_rel).is_absolute()
    assert Path(spec.dockerfile_rel).name == "Dockerfile"


def test_cleanup_swallows_remove_failures(tmp_path: Path) -> None:
    """Image-cleanup errors don't propagate — they're hygiene, not run
    failure. The next run is responsible for handling stale images."""

    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "fake.Dockerfile").write_text("FROM scratch")
    (tmp_path / "docker" / "ctx").mkdir()

    class _ExplodingClient(_FakeClient):
        def remove(self, *, image: str, force: bool = False) -> None:
            raise RuntimeError("docker daemon angry")

    specs = (
        ImageSpec(
            tag="bench-clear/freshly-built",
            dockerfile_rel="docker/fake.Dockerfile",
            build_context_rel="docker/ctx",
        ),
    )
    mgr = ImageManager(repo_root=tmp_path, specs=specs)
    mgr._client = _ExplodingClient(present_tags=set())
    asyncio.run(mgr.ensure_all())
    # Should not raise.
    asyncio.run(mgr.cleanup())
