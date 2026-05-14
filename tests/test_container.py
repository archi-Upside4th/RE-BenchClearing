"""B.3 unit tests. Docker daemon required tests are skipped when unavailable."""

from __future__ import annotations

import shutil

import pytest

from bench_clear.core.container import DOCKER_OK, Container, RunNetwork


def _docker_running() -> bool:
    if not DOCKER_OK:
        return False
    if not shutil.which("docker"):
        return False
    try:
        import docker  # type: ignore[import-untyped]

        c = docker.from_env()
        c.ping()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _docker_running(), reason="docker daemon not available")


@pytest.mark.asyncio
async def test_run_network_lifecycle(tmp_path) -> None:
    net = RunNetwork(run_id="t-net", blocked=False)
    await net.setup()
    try:
        assert net.proxy_url is None
    finally:
        await net.teardown()


def test_no_proxy_includes_extras() -> None:
    """Pure unit: build_env shape without touching docker."""
    net = RunNetwork(run_id="t-env", blocked=True)
    c = Container(image="alpine", network=net, extra_no_proxy=["veto", "anvil"])
    env = c._build_env()
    assert env["HTTPS_PROXY"] == "http://squid:8084"
    assert "veto" in env["NO_PROXY"].split(",")
    assert "anvil" in env["NO_PROXY"].split(",")
    assert "localhost" in env["NO_PROXY"].split(",")


@pytest.mark.asyncio
async def test_run_network_is_bridge_with_nat(tmp_path) -> None:
    """RunNetwork creates a normal bridge network so anvil's --fork-url
    has direct internet access. Egress is gated at the application
    layer via HTTPS_PROXY=http://squid:8084 (set by Container._build_env
    when blocked=True) rather than at the docker-network layer.

    The previous design tried `internal=True` for defense-in-depth, but
    that broke anvil's mainnet fork (anvil itself can't reach the RPC
    provider). BlockedNetwork's dual-network setup (used by detect mode)
    is still available for runs that want the stricter isolation.
    """

    net = RunNetwork(run_id="t-bridge", blocked=False)
    await net.setup()
    try:
        details = net._network.attrs
        # `Internal` should be False (or missing — both mean "has NAT").
        assert not details.get("Internal", False), (
            "RunNetwork is intentionally a normal bridge so workload "
            "containers (anvil) have direct egress; was set internal=True."
        )
    finally:
        await net.teardown()
