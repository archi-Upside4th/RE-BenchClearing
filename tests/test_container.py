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
async def test_run_network_is_internal(tmp_path) -> None:
    """Egress must go through squid only — verify the docker network is
    created with internal=True so containers have no direct internet route.

    This is a regression test for the audit finding that RunNetwork used to
    create a default bridge with NAT, letting agents bypass the allowlist
    whenever blocked=False slipped through.
    """

    net = RunNetwork(run_id="t-internal", blocked=False)
    await net.setup()
    try:
        # docker SDK exposes the attrs dict; the IPAM/Internal field on the
        # network reflects the create-time flag.
        details = net._network.attrs
        assert details.get("Internal") is True, (
            "RunNetwork must be internal=True so agents can't NAT-egress "
            "directly to the host network."
        )
    finally:
        await net.teardown()
