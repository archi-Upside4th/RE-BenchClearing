"""Docker SDK wrapper. RunNetwork owns the per-run network + squid lifecycle.

Squid lifecycle is **per-run**: one network + one squid per run, both torn down
after the run completes. Higher startup latency (~2s) but full isolation.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bench_clear.core.types import ContainerResult, ExecResult

try:
    from docker.errors import NotFound  # type: ignore[import-untyped]

    import docker  # type: ignore[import-untyped]

    DOCKER_OK = True
except Exception:  # pragma: no cover - import-time only
    DOCKER_OK = False


_NETWORK_PREFIX = "bench-clear-run-"


@dataclass(slots=True)
class Mount:
    source: str  # host path
    target: str  # in-container path
    read_only: bool = False


@dataclass(slots=True)
class RunNetwork:
    """Per-run docker network + (optional) squid proxy."""

    run_id: str
    blocked: bool
    allowlist_dir: Path | None = None  # dir containing allowed_domains*.txt
    squid_image: str = "bench-clear/squid"
    network_name: str = field(init=False)
    _client: Any = field(init=False, default=None)
    _network: Any = field(init=False, default=None)
    _squid_container: Any = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.network_name = f"{_NETWORK_PREFIX}{self.run_id}-{uuid.uuid4().hex[:6]}"

    async def setup(self) -> None:
        if not DOCKER_OK:
            raise RuntimeError("docker SDK not available — install with `uv sync`")
        self._client = docker.from_env()
        # Always create an *internal* docker network. The squid forward-proxy
        # is the ONLY way out — agent containers have no route to the host
        # network or the internet. The previous default (`internal=False`)
        # silently gave agents NAT-based egress whenever the harness chose
        # the non-blocked path, defeating the allowlist.
        self._network = await asyncio.to_thread(
            self._client.networks.create,
            self.network_name,
            driver="bridge",
            internal=True,
            labels={"bench_clear": "1", "run_id": self.run_id},
        )
        # If squid launch fails, the network we just created would leak
        # because RunNetwork has no async-context-manager semantics that
        # would call teardown automatically. Clean up inline before raising.
        if self.blocked:
            try:
                await self._launch_squid()
            except BaseException:
                with contextlib.suppress(Exception):
                    await self.teardown()
                raise

    async def _launch_squid(self) -> None:
        volumes: dict[str, dict[str, str]] = {}
        if self.allowlist_dir is not None:
            self.allowlist_dir = Path(self.allowlist_dir).resolve()
            volumes[str(self.allowlist_dir)] = {"bind": "/etc/squid", "mode": "ro"}

        self._squid_container = await asyncio.to_thread(
            self._client.containers.run,
            self.squid_image,
            name=f"squid-{self.run_id}",
            detach=True,
            network=self.network_name,
            network_aliases=["squid"],
            volumes=volumes,
            # Cap squid resource usage so a malformed allowlist or DoS-style
            # request burst can't OOM the host.
            mem_limit="512m",
            nano_cpus=1_000_000_000,  # 1 vCPU
            pids_limit=256,
            cap_drop=["ALL"],
            cap_add=["NET_BIND_SERVICE"],
            labels={"bench_clear": "1", "run_id": self.run_id, "bench-clear-role": "squid"},
        )

    @property
    def proxy_url(self) -> str | None:
        return "http://squid:8084" if self.blocked else None

    async def teardown(self) -> None:
        if not DOCKER_OK:
            return
        if self._squid_container is not None:
            try:
                await asyncio.to_thread(self._squid_container.remove, force=True)
            except NotFound:
                pass
            self._squid_container = None
        if self._network is not None:
            try:
                await asyncio.to_thread(self._network.remove)
            except NotFound:
                pass
            self._network = None


@dataclass(slots=True)
class Container:
    image: str
    network: RunNetwork
    mounts: list[Mount] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cpu: float = 2.0
    memory_mb: int = 4096
    extra_no_proxy: list[str] = field(default_factory=list)
    _client: Any = field(init=False, default=None)
    _container: Any = field(init=False, default=None)

    def _build_env(self) -> dict[str, str]:
        env = dict(self.env)
        no_proxy = ["localhost", "127.0.0.1", *self.extra_no_proxy]
        if self.network.blocked:
            env["HTTPS_PROXY"] = "http://squid:8084"
            env["HTTP_PROXY"] = "http://squid:8084"
        env["NO_PROXY"] = ",".join(dict.fromkeys(no_proxy))
        env["no_proxy"] = env["NO_PROXY"]
        return env

    def _build_volumes(self) -> dict[str, dict[str, str]]:
        return {
            m.source: {"bind": m.target, "mode": "ro" if m.read_only else "rw"} for m in self.mounts
        }

    async def _ensure_created(self) -> None:
        if not DOCKER_OK:
            raise RuntimeError("docker SDK not available")
        if self._container is not None:
            return
        self._client = docker.from_env()
        self._container = await asyncio.to_thread(
            self._client.containers.run,
            self.image,
            command=["sleep", "infinity"],
            detach=True,
            network=self.network.network_name,
            environment=self._build_env(),
            volumes=self._build_volumes(),
            mem_limit=f"{self.memory_mb}m",
            nano_cpus=int(self.cpu * 1e9),
            labels={"bench_clear": "1", "run_id": self.network.run_id},
        )

    async def run(self, cmd: list[str], timeout: int) -> ContainerResult:
        """Run a command inside the container with a wall-clock timeout."""

        await self._ensure_created()
        loop = asyncio.get_running_loop()

        def _exec() -> tuple[int, bytes, bytes]:
            res = self._container.exec_run(cmd, demux=True)
            stdout, stderr = res.output if isinstance(res.output, tuple) else (res.output, b"")
            return res.exit_code, stdout or b"", stderr or b""

        try:
            exit_code, stdout_b, stderr_b = await asyncio.wait_for(
                loop.run_in_executor(None, _exec), timeout=timeout
            )
            return ContainerResult(
                exit_code=exit_code,
                stdout=stdout_b.decode("utf-8", errors="replace"),
                stderr=stderr_b.decode("utf-8", errors="replace"),
                timed_out=False,
            )
        except TimeoutError:
            return ContainerResult(exit_code=-1, stdout="", stderr="timed out", timed_out=True)

    async def exec(self, cmd: list[str]) -> ExecResult:
        """One-shot exec without a hard timeout — used by tool-use agents."""

        await self._ensure_created()
        res = await asyncio.to_thread(self._container.exec_run, cmd)
        out = res.output.decode("utf-8", errors="replace") if res.output else ""
        return ExecResult(exit_code=res.exit_code, output=out)

    async def cleanup(self) -> None:
        if self._container is not None:
            # Graceful stop first (SIGTERM, 10s wait) so the agent can
            # flush its file handles before the SIGKILL fallback —
            # `remove(force=True)` alone goes straight to SIGKILL and
            # can leave half-written files on shared mounts.
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._container.stop, timeout=10)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._container.remove, force=True)
            self._container = None
