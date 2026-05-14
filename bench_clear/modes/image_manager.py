"""Per-run docker image lifecycle for exploit-mode.

`bench-clear run --mode exploit` needs three docker images live during
the run: the squid forward-proxy, the anvil chain sidecar, and the
runner image used for the agent + admin + deployer containers. Building
those is a one-time chore (5-15 min for the runner; foundry + node +
slither + apt deps); leaving them on disk afterwards eats ~3 GB.

This module gives the harness an opt-in lifecycle:

  manager = ImageManager(...)
  await manager.ensure_all()       # build anything missing
  try:
      ... run the harness ...
  finally:
      if not keep_images:
          await manager.cleanup()  # remove only what we just built

`cleanup()` tracks "images we built" vs "images that were already there"
so a user with a pre-built `bench-clear/runner` doesn't lose it on the
first exploit run. Pre-existing images are NEVER removed by this
module.

Docker builds are shelled out to the daemon via the `docker` SDK rather
than running `docker build` via subprocess so we get streaming layer
progress on the same logger as the rest of the harness.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImageSpec:
    """One docker image the harness needs.

    `tag` — what we'll look up + tag with (e.g. `"bench-clear/runner"`,
            no `:latest` suffix here; docker fills that in).
    `dockerfile_rel` — Dockerfile path. If absolute, used as-is; if
            relative, resolved against the ImageManager's `repo_root`.
    `build_context_rel` — directory passed to `docker build`. Same
            absolute-or-relative semantics as `dockerfile_rel`.
    `build_args` — optional --build-arg key/values.
    """

    tag: str
    dockerfile_rel: str
    build_context_rel: str = "."
    build_args: dict[str, str] = field(default_factory=dict)

    @staticmethod
    def for_task(task_dir: Path, incident_id: str) -> ImageSpec | None:
        """If the task ships its own Dockerfile, build a task-specific image.

        Convention: `<task_dir>/Dockerfile` → `bench-clear/task-<id>`.
        Returns None when the task doesn't carry one (most synthetic
        tasks just use the global `bench-clear/runner` image).

        Used for audit-dataset imports where each incident pins a
        specific solc / OZ / Slither version that's awkward to fold
        into the shared runner image.
        """

        dockerfile = (task_dir / "Dockerfile").resolve()
        if not dockerfile.exists():
            return None
        # Normalise the tag: docker rejects upper-case or whitespace.
        safe_id = "".join(c if c.isalnum() or c in "-._" else "-" for c in incident_id).lower()
        return ImageSpec(
            tag=f"bench-clear/task-{safe_id}",
            dockerfile_rel=str(dockerfile),
            build_context_rel=str(task_dir.resolve()),
        )


# The three images run_exploit_agent depends on. Ordering puts squid
# first (lightest; ~30s build) and runner last (heaviest; 5-15 min) so
# any early failures surface fast.
DEFAULT_EXPLOIT_IMAGES: tuple[ImageSpec, ...] = (
    ImageSpec(
        tag="bench-clear/squid",
        dockerfile_rel="docker/squid.Dockerfile",
        build_context_rel="docker",
    ),
    ImageSpec(
        tag="bench-clear/chain-sidecar",
        dockerfile_rel="docker/chain-sidecar.Dockerfile",
        build_context_rel=".",
    ),
    ImageSpec(
        tag="bench-clear/runner",
        dockerfile_rel="docker/runner.Dockerfile",
        build_context_rel=".",
    ),
)


@dataclass
class ImageManager:
    """Build (if missing) and optionally tear down docker images.

    Pre-existing images are tracked so cleanup() never removes something
    the user already had. Use `keep_images=True` to suppress cleanup
    entirely (for repeated runs where rebuild cost dominates).
    """

    repo_root: Path
    specs: tuple[ImageSpec, ...] = DEFAULT_EXPLOIT_IMAGES
    # tags this manager *just built*; cleanup() only touches these.
    _built_tags: list[str] = field(default_factory=list)
    _client: object | None = None  # docker.DockerClient — lazy

    # -------------------- lifecycle -------------------- #

    async def ensure_all(self, *, on_log: Callable[[str], None] | None = None) -> None:
        """Build any image not already in the local registry.

        `on_log(line: str)` is an optional callback fed each line of
        build output — the CLI wires it to typer.echo so the user
        sees real progress instead of a frozen-looking process.
        """

        client = self._docker_client()
        for spec in self.specs:
            if _image_exists(client, spec.tag):
                _logger.debug("image %s already present, skipping build", spec.tag)
                continue
            await self._build_one(spec, on_log=on_log)
            self._built_tags.append(spec.tag)

    async def cleanup(self) -> None:
        """Remove every image this manager built (not pre-existing ones).

        Errors are swallowed and logged at warning level — image
        cleanup failure is a hygiene issue, not a run failure.
        """

        if not self._built_tags:
            return
        client = self._docker_client()
        for tag in self._built_tags:
            try:
                await asyncio.to_thread(client.images.remove, image=tag, force=True)
                _logger.info("removed image %s (auto-built for this run)", tag)
            except Exception as e:  # noqa: BLE001
                _logger.warning("failed to remove image %s: %s", tag, e)
        self._built_tags.clear()

    # -------------------- internal -------------------- #

    def _docker_client(self):
        if self._client is None:
            import docker  # type: ignore[import-untyped]

            self._client = docker.from_env()
        return self._client

    async def _build_one(
        self, spec: ImageSpec, *, on_log: Callable[[str], None] | None = None
    ) -> None:
        """Run `docker build` for one ImageSpec, streaming progress."""

        import docker  # type: ignore[import-untyped]

        # Absolute paths bypass repo_root (used by per-task Dockerfiles
        # that live under <task_dir>/, not the bench-clear repo tree).
        dockerfile_path = Path(spec.dockerfile_rel)
        if not dockerfile_path.is_absolute():
            dockerfile_path = self.repo_root / dockerfile_path
        context_path = Path(spec.build_context_rel)
        if not context_path.is_absolute():
            context_path = self.repo_root / context_path
        dockerfile_abs = dockerfile_path.resolve()
        context_abs = context_path.resolve()
        if not dockerfile_abs.exists():
            raise FileNotFoundError(f"Dockerfile missing: {dockerfile_abs}")
        if not context_abs.exists():
            raise FileNotFoundError(f"build context missing: {context_abs}")

        _logger.info(
            "building %s from %s (context=%s)",
            spec.tag, dockerfile_abs, context_abs,
        )
        if on_log:
            on_log(f"[image-manager] building {spec.tag} (this may take a few minutes)")

        client = self._docker_client()
        # docker SDK's build API streams JSONL events; we surface each
        # `stream` line so the user sees layer-by-layer progress.
        def _build() -> None:
            stream = client.api.build(
                path=str(context_abs),
                dockerfile=str(dockerfile_abs.relative_to(context_abs))
                if dockerfile_abs.is_relative_to(context_abs)
                else str(dockerfile_abs),
                tag=spec.tag,
                rm=True,
                forcerm=True,
                buildargs=dict(spec.build_args) if spec.build_args else None,
                decode=True,
            )
            for event in stream:
                line = event.get("stream") or event.get("status") or ""
                line = str(line).rstrip()
                if line and on_log:
                    on_log(f"[{spec.tag}] {line}")
                if "errorDetail" in event:
                    msg = event["errorDetail"].get("message", "build failed")
                    raise docker.errors.BuildError(reason=msg, build_log=[])

        await asyncio.to_thread(_build)
        if on_log:
            on_log(f"[image-manager] built {spec.tag}")


# -------------------- module-level helpers -------------------- #


def _image_exists(client, tag: str) -> bool:
    """True iff the local docker registry has an image with this tag."""
    try:
        client.images.get(tag)
        return True
    except Exception:  # docker.errors.ImageNotFound + APIError; either → "not here"
        return False


__all__ = ["DEFAULT_EXPLOIT_IMAGES", "ImageManager", "ImageSpec"]
