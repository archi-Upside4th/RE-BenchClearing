"""Per-run network-isolation primitives.

`BlockedNetwork` spins up a squid sidecar container exposed on a host port and
exports an `HTTPS_PROXY` URL. All outbound HTTPS from the harness then routes
through squid, which enforces the SNI allowlist defined by
`configs/proxy_allowlist.yaml`.

This is process-level isolation: the harness's own HTTP calls (httpx etc.)
honor `HTTPS_PROXY`, and the agent — being a Python adapter inside the
harness — cannot bypass it because the only HTTP client available is the
shared httpx session.

For CLI agents (claude-code / codex / opencode) that run as separate
processes inside their own container, the same squid sidecar is shared:
those containers join the same docker network and use `http://squid:8084`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("bench_clear.network")

try:
    from docker.errors import NotFound  # type: ignore[import-untyped]

    import docker  # type: ignore[import-untyped]

    DOCKER_OK = True
except Exception:  # pragma: no cover
    DOCKER_OK = False


def _free_port() -> int:
    """Find an ephemeral free port on 127.0.0.1.

    There's an unavoidable TOCTOU window between us closing the probe
    socket and docker actually publishing the port: another process can
    grab the port in between. The reaper-level fix is to keep the docker
    `containers.run` call resilient to "port already in use" — but at
    minimum, set SO_REUSEPORT/SO_REUSEADDR on the probe so we don't get
    a TIME_WAIT collision on rapid batch runs, and let the kernel pick
    a port we know the OS just released.
    """

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DockerDaemonUnavailable(RuntimeError):
    """Raised when Docker daemon is not reachable but isolation was requested."""


@dataclass(slots=True)
class BlockedNetwork:
    """Per-run squid sidecar exposing HTTPS_PROXY on a host port.

    Lifecycle is `async with`:

        async with BlockedNetwork(run_id="...", allowlist_dir=Path(...)) as proxy_url:
            os.environ["HTTPS_PROXY"] = proxy_url
            ...
    """

    run_id: str
    allowlist_dir: Path
    squid_image: str = "bench-clear/squid"
    host_bind: str = "127.0.0.1"
    # Egress mode:
    # - 'strict' (default): agent network is `internal=True` so containers
    #   on it CANNOT reach the outside world directly; the only path out is
    #   the squid sidecar, which is dual-homed on a separate egress bridge.
    #   This is the only mode that actually enforces the allowlist on
    #   containerized CLI agents.
    # - 'porous': single bridge with NAT — squid is *available* but agents
    #   that ignore HTTPS_PROXY can bypass it. Kept for backward compat /
    #   environments where docker-in-docker prevents `internal` networks.
    egress_mode: str = "strict"
    network_name: str = field(init=False, default="")
    egress_network_name: str = field(init=False, default="")
    host_port: int = field(init=False, default=0)
    _client: Any = field(init=False, default=None, repr=False)
    _network: Any = field(init=False, default=None, repr=False)
    _egress_network: Any = field(init=False, default=None, repr=False)
    _squid: Any = field(init=False, default=None, repr=False)
    _proxy_url: str = field(init=False, default="")

    def __post_init__(self) -> None:
        self.network_name = f"bench-clear-net-{self.run_id}"
        self.egress_network_name = f"bench-clear-egress-{self.run_id}"

    @property
    def proxy_url(self) -> str:
        return self._proxy_url

    async def __aenter__(self) -> str:
        await self.setup()
        return self.proxy_url

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.teardown()

    async def setup(self) -> None:
        if not DOCKER_OK:
            raise DockerDaemonUnavailable(
                "docker SDK not importable — install with `uv sync`"
            )
        try:
            self._client = docker.from_env()
            self._client.ping()
        except Exception as e:
            raise DockerDaemonUnavailable(
                f"docker daemon not reachable: {e}. "
                "Start Docker Desktop / OrbStack first."
            ) from e

        # Wrap the multi-step setup in try/except so a partial failure
        # tears the already-created resources down before propagating. Per
        # Python's async-context-manager semantics, `__aexit__` is NOT
        # called when `__aenter__` raises — so the only protection against
        # leaks is to clean up *inside* setup itself. Previously the network
        # / squid pair leaked whenever any later step failed.
        try:
            await self._setup_inner()
        except BaseException:
            with contextlib.suppress(Exception):
                await self.teardown()
            raise

    async def _setup_inner(self) -> None:
        # 1. networks
        #
        # strict mode: two bridges.
        #   - bench-clear-net-<rid>      : internal=True (no NAT). Agents live here.
        #   - bench-clear-egress-<rid>   : default bridge (NAT to outside). Squid
        #                               is dual-homed on both so it's the only
        #                               way out.
        # porous mode: single bridge with NAT (legacy behaviour).
        try:
            strict = self.egress_mode == "strict"
            self._network = await asyncio.to_thread(
                self._client.networks.create,
                self.network_name,
                driver="bridge",
                internal=strict,
                labels={
                    "bench_clear": "1",
                    "run_id": self.run_id,
                    "bench-clear-role": "agent-net",
                    "bench-clear-egress": self.egress_mode,
                },
            )
            if strict:
                self._egress_network = await asyncio.to_thread(
                    self._client.networks.create,
                    self.egress_network_name,
                    driver="bridge",
                    internal=False,
                    labels={
                        "bench_clear": "1",
                        "run_id": self.run_id,
                        "bench-clear-role": "egress-net",
                    },
                )
        except Exception as e:
            raise DockerDaemonUnavailable(f"failed to create network: {e}") from e

        # 2. squid sidecar — start on the agent (internal) network so its
        # `squid` alias resolves there, then *also* attach the egress network
        # so it can reach the outside world.
        # _free_port() probes then closes, so there's a TOCTOU window;
        # retry a small number of times if docker reports the port busy.
        self.host_port = _free_port()
        port_bindings = {"8084/tcp": (self.host_bind, self.host_port)}
        # Mount read-only: the entrypoint now renders squid.conf into a
        # tmpfs runtime dir, so the host allowlist directory never needs
        # to be writable from inside the container. This matches the
        # tighter mode already used by bench_clear.core.container.RunNetwork.
        volumes = {
            str(self.allowlist_dir.resolve()): {"bind": "/etc/squid", "mode": "ro"},
        }
        last_exc: Exception | None = None
        for _attempt in range(3):
            try:
                self._squid = await asyncio.to_thread(
                    self._client.containers.run,
                    self.squid_image,
                    name=f"squid-{self.run_id}",
                    detach=True,
                    network=self.network_name,
                    ports=port_bindings,
                    volumes=volumes,
                    # Resource caps + capability drop: same as
                    # bench_clear.core.container.RunNetwork.
                    mem_limit="512m",
                    nano_cpus=1_000_000_000,  # 1 vCPU
                    pids_limit=256,
                    cap_drop=["ALL"],
                    cap_add=["NET_BIND_SERVICE"],
                    labels={
                        "bench_clear": "1",
                        "run_id": self.run_id,
                        "bench-clear-role": "squid",
                    },
                )
                break
            except Exception as e:  # noqa: BLE001 — docker exception types vary
                last_exc = e
                # Only retry on port-bind collisions; other failures (image
                # missing, daemon error) are not transient.
                msg = str(e).lower()
                if "port is already allocated" not in msg and "bind" not in msg:
                    raise
                self.host_port = _free_port()
                port_bindings = {"8084/tcp": (self.host_bind, self.host_port)}
        else:
            assert last_exc is not None
            raise last_exc
        # Reconnect on agent-net with alias=squid. If the reconnect fails,
        # squid is unreachable on the agent network and every subsequent
        # agent call goes straight to a connection error — but the harness
        # would treat it as an agent failure. Surface the misconfig
        # explicitly so the outer setup() teardown wrapper cleans up.
        await asyncio.to_thread(
            self._client.api.disconnect_container_from_network,
            self._squid.id,
            self.network_name,
        )
        try:
            await asyncio.to_thread(
                self._client.api.connect_container_to_network,
                self._squid.id,
                self.network_name,
                aliases=["squid"],
            )
        except Exception as e:  # noqa: BLE001
            raise DockerDaemonUnavailable(
                f"failed to reconnect squid on agent network with "
                f"alias=squid: {e}"
            ) from e
        # Attach squid to the egress bridge so it has a path to the internet.
        if self.egress_mode == "strict" and self._egress_network is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    self._client.api.connect_container_to_network,
                    self._squid.id,
                    self.egress_network_name,
                )

        # 3. wait for squid to bind the published port. The container
        # has to: (a) image-pull on cold runtime, (b) start, (c) get
        # disconnected from the default bridge and reconnected on the
        # internal agent network — the published port momentarily
        # goes offline during the swap. On warm runtimes this all
        # completes in <2s; on cold OrbStack / Docker Desktop VMs or
        # under resource pressure it can easily take 15-25s. Default
        # 30s wall-clock cap; override via BENCH_CLEAR_SQUID_WAIT_S.
        wait_s = float(os.environ.get("BENCH_CLEAR_SQUID_WAIT_S", "30"))
        attempts = max(1, int(wait_s / 0.25))
        for i in range(attempts):
            if await asyncio.to_thread(self._port_reachable):
                if i > 8:  # > 2s: surface a one-liner so user knows it's not stuck
                    logger.info(
                        "squid came up after %.1fs on %s:%d",
                        (i + 1) * 0.25, self.host_bind, self.host_port,
                    )
                break
            await asyncio.sleep(0.25)
        else:
            # The outer setup() wraps everything in try/except and calls
            # teardown on any raise — don't double-teardown here.
            raise DockerDaemonUnavailable(
                f"squid did not become reachable on {self.host_bind}:{self.host_port} "
                f"within {wait_s:.0f}s. "
                f"Bump via `BENCH_CLEAR_SQUID_WAIT_S=60` if your docker runtime is "
                f"slow to pull/start. Check `docker logs $(docker ps --filter "
                f"label=bench_clear-role=squid -q | head -1)` for squid errors."
            )

        self._proxy_url = f"http://{self.host_bind}:{self.host_port}"
        logger.info("BlockedNetwork up: %s (squid container %s)", self._proxy_url, self._squid.id[:12])

    def _port_reachable(self) -> bool:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect((self.host_bind, self.host_port))
                return True
        except Exception:
            return False

    async def teardown(self) -> None:
        if not DOCKER_OK:
            return
        if self._squid is not None:
            with contextlib.suppress(NotFound, Exception):
                await asyncio.to_thread(self._squid.remove, force=True)
            self._squid = None
        if self._network is not None:
            with contextlib.suppress(NotFound, Exception):
                await asyncio.to_thread(self._network.remove)
            self._network = None
        if self._egress_network is not None:
            with contextlib.suppress(NotFound, Exception):
                await asyncio.to_thread(self._egress_network.remove)
            self._egress_network = None
        logger.info("BlockedNetwork torn down: %s", self.network_name)

    # ------------------------------------------------------------------
    # N-15: hook for CLI agent containers
    # ------------------------------------------------------------------

    def make_cli_container_env(self, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        """Env that a CLI agent container needs to route HTTPS through this
        BlockedNetwork's squid sidecar.

        The container must be started on `self.network_name` so the in-network
        alias `squid` resolves. NO_PROXY excludes local services that should
        not be re-routed.
        """

        env = {
            "HTTPS_PROXY": "http://squid:8084",
            "HTTP_PROXY": "http://squid:8084",
            "NO_PROXY": "localhost,127.0.0.1,squid,anvil,veto",
            "no_proxy": "localhost,127.0.0.1,squid,anvil,veto",
        }
        if extra_env:
            env.update(extra_env)
        return env


def render_allowlist_dir(allowlist_yaml: Path, out_dir: Path) -> Path:
    """Render the squid allowlist files into a directory squid can mount."""

    from bench_clear.policy.proxy_config import load_allowlist, write_allowlist_files

    out_dir.mkdir(parents=True, exist_ok=True)
    al = load_allowlist(allowlist_yaml)
    write_allowlist_files(al, out_dir)
    # the squid image expects squid.conf.template at /etc/squid; copy it in
    template_src = Path(__file__).resolve().parent.parent.parent / "docker" / "squid" / "squid.conf.template"
    if template_src.exists():
        (out_dir / "squid.conf.template").write_text(template_src.read_text())
    return out_dir
