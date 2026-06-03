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


def get_image_digest(image_tag: str) -> str:
    """Return `sha256:<hex>` of the local image with this tag, or '' on miss.

    Used by the repro-metadata layer to record exactly which image bytes
    a run consumed — so a re-run on the same tag but a different pulled
    digest can be distinguished from a true reproduction. Best-effort:
    swallows any docker error (daemon down, image not pulled yet, SDK
    not installed) and returns ''. The caller decides whether an empty
    digest is acceptable.
    """

    if not DOCKER_OK:
        return ""
    try:
        client = docker.from_env()
        img = client.images.get(image_tag)
        return str(img.id or "")
    except Exception:  # noqa: BLE001 — best-effort, never break the run
        return ""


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
        # Bridge network with NAT — the agent is gated by
        # HTTPS_PROXY=squid:8084 (squid enforces the allowlist). Not
        # `internal=True`: that blocks anvil's --fork-url. BlockedNetwork
        # offers the stricter dual-network setup when needed.
        self._network = await asyncio.to_thread(
            self._client.networks.create,
            self.network_name,
            driver="bridge",
            internal=False,
            labels={"bench_clear": "1", "run_id": self.run_id},
        )
        try:
            if self.blocked:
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

        # docker-py no longer accepts `network_aliases=` on containers.run;
        # bring the container up on the network and reattach with the
        # alias via the low-level API. Same pattern BlockedNetwork (and
        # ExploitEnvironment._launch) use elsewhere.
        self._squid_container = await asyncio.to_thread(
            self._client.containers.run,
            self.squid_image,
            name=f"squid-{self.run_id}",
            detach=True,
            network=self.network_name,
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
        with contextlib.suppress(Exception):
            await asyncio.to_thread(
                self._client.api.disconnect_container_from_network,
                self._squid_container.id,
                self.network_name,
            )
        await asyncio.to_thread(
            self._client.api.connect_container_to_network,
            self._squid_container.id,
            self.network_name,
            aliases=["squid"],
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
        # Verify the image exists locally BEFORE containers.run(). docker-py
        # auto-pulls a missing image; our agent images (bench-clear/agents/*)
        # are built locally and not on any registry, so the pull 404s and the
        # raw docker error aborts the whole run with a truncated JSONL (no
        # run_end). Convert it to a clear, catchable RuntimeError so the
        # orchestrator can finalize the run cleanly and tell the user to build.
        try:
            await asyncio.to_thread(self._client.images.get, self.image)
        except Exception as e:  # noqa: BLE001 — docker.errors.ImageNotFound / APIError
            raise RuntimeError(
                f"agent image {self.image!r} not found locally — build it with "
                f"`bench build-cli-images` (or `make docker-all`)"
            ) from e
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

    async def run_streaming(
        self,
        cmd: list[str],
        *,
        timeout: int,
        on_stdout_line: Any = None,
    ) -> ContainerResult:
        """Like `run()`, but invokes `on_stdout_line(line)` for each stdout
        line as it's produced (instead of after exec exits).

        Used by the live-dashboard path so the dashboard can advance
        per-tool-use as the CLI agent streams stream-json / NDJSON.
        When `on_stdout_line` is None, behavior is byte-identical to
        `run()` — same return shape, same timeout semantics, same
        timed_out flag. Stderr is collected separately and returned in
        the final ContainerResult; only stdout streams to the callback
        because that's where the structured event stream lives.

        Implementation note: docker-py's `exec_run(stream=True)` returns
        a generator that does NOT separate stdout / stderr (demux=True
        + stream=True yields raw frames you'd have to parse the Docker
        multiplex protocol on). We instead use the low-level client's
        `exec_create` + `exec_start(stream=True, demux=True)` which
        gives clean (stdout_chunk, stderr_chunk) tuples. The whole
        streaming side runs in a worker thread to keep the asyncio
        event loop alive for `update_judge` / `set_phase` calls.
        """

        await self._ensure_created()
        loop = asyncio.get_running_loop()
        client_api = self._client.api  # low-level docker API

        def _stream() -> tuple[int, str, str]:
            exec_id = client_api.exec_create(
                self._container.id, cmd=cmd, stdout=True, stderr=True, tty=False,
            )["Id"]
            stream = client_api.exec_start(exec_id, stream=True, demux=True)
            stdout_buf: list[str] = []
            stderr_buf: list[str] = []
            line_carry = ""
            try:
                for frame in stream:
                    # `demux=True` yields a (stdout_bytes, stderr_bytes)
                    # tuple per frame; either side can be None.
                    out_b, err_b = frame if isinstance(frame, tuple) else (frame, None)
                    if err_b:
                        stderr_buf.append(err_b.decode("utf-8", errors="replace"))
                    if not out_b:
                        continue
                    chunk = out_b.decode("utf-8", errors="replace")
                    stdout_buf.append(chunk)
                    if on_stdout_line is None:
                        continue
                    # Split on newlines, carrying the partial tail to the
                    # next chunk so a half-arrived stream-json line isn't
                    # handed to the callback as two broken halves.
                    line_carry += chunk
                    while "\n" in line_carry:
                        line, line_carry = line_carry.split("\n", 1)
                        if line:
                            try:
                                on_stdout_line(line)
                            except Exception:  # noqa: BLE001 — UI hiccups must not abort the agent
                                pass
            finally:
                # Flush any final line that wasn't newline-terminated.
                if on_stdout_line is not None and line_carry.strip():
                    try:
                        on_stdout_line(line_carry)
                    except Exception:  # noqa: BLE001
                        pass
            info = client_api.exec_inspect(exec_id)
            rc = int(info.get("ExitCode") or 0)
            return rc, "".join(stdout_buf), "".join(stderr_buf)

        try:
            rc, stdout, stderr = await asyncio.wait_for(
                loop.run_in_executor(None, _stream), timeout=timeout
            )
            return ContainerResult(
                exit_code=rc, stdout=stdout, stderr=stderr, timed_out=False
            )
        except TimeoutError:
            return ContainerResult(
                exit_code=-1, stdout="", stderr="timed out", timed_out=True
            )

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
