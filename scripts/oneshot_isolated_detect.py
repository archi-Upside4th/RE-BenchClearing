"""One-shot isolated detect run with full evidence dump.

NOT part of the bench-clear package — strictly a manual research aid.

What it does (no harness code changes):
  1. Loads .env (GEMINI/OPENROUTER keys)
  2. Brings up the BlockedNetwork (squid sidecar)
  3. Calls OpenRouterDetectAgent on data/tasks/synth-nft-lending-002
  4. Grabs squid's /var/log/squid/access.log out of the container
  5. Tears down
  6. Runs ClaimMatchGrader on the response
  7. Saves EVERYTHING to runs/oneshot-<timestamp>/:
       - audit.md           (model response)
       - metadata.json      (model id, tokens, latency, cost)
       - grade.json         (ClaimMatch result)
       - squid_access.log   (every CONNECT squid saw)
       - summary.txt        (human-readable digest)
  8. Prints the summary path so you can open the folder.

Run:
    cd /Users/ppaksu/RE-BenchClearing
    uv run python scripts/oneshot_isolated_detect.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from bench_clear.agents.api.openrouter_adapter import OpenRouterDetectAgent
from bench_clear.core.dotenv import load_dotenv
from bench_clear.core.network import BlockedNetwork, render_allowlist_dir
from bench_clear.core.storage import JsonlWriter
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext
from bench_clear.modes.detect import ClaimMatchGrader

TASK_DIR = Path("data/tasks/synth-nft-lending-002")
ALLOWLIST = Path("configs/proxy_allowlist.yaml")


def _grab_squid_log(container_name: str) -> str:
    """docker exec into the live squid container and dump access.log."""
    try:
        rc = subprocess.run(
            ["docker", "exec", container_name, "cat", "/var/log/squid/access.log"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return rc.stdout if rc.returncode == 0 else f"(docker exec failed: {rc.stderr})"
    except Exception as e:
        return f"(exception: {e!r})"


async def main() -> Path:
    load_dotenv()
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_dir = Path("runs") / f"oneshot-{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[setup] output directory: {out_dir}")

    allowlist_dir = Path(tempfile.mkdtemp(prefix="bench-clear-oneshot-"))
    render_allowlist_dir(ALLOWLIST, allowlist_dir)

    bn = BlockedNetwork(run_id=f"oneshot-{ts}", allowlist_dir=allowlist_dir)
    await bn.setup()
    print(f"[setup] squid container: squid-oneshot-{ts}")
    print(f"[setup] proxy_url:       {bn.proxy_url}")

    squid_log = ""
    try:
        os.environ["HTTPS_PROXY"] = bn.proxy_url
        os.environ["HTTP_PROXY"] = bn.proxy_url

        ctx = RunContext(
            run_id=f"oneshot-{ts}",
            network_mode="blocked",
            storage=JsonlWriter(f"oneshot-{ts}", base_dir=Path("/tmp")),
        )
        task = Task.from_dir(TASK_DIR)

        print("[call] OpenRouter detect agent — this can take 30–90s on free tier…")
        output = await OpenRouterDetectAgent().run(task, EvalMode.DETECT, ctx)
        print(
            f"[call] done. raw_len={len(output.raw)} "
            f"tokens={output.metadata.get('input_tokens')}/{output.metadata.get('output_tokens')} "
            f"latency={output.metadata.get('latency_s'):.2f}s"
        )

        # capture squid log BEFORE teardown
        squid_log = _grab_squid_log(f"squid-oneshot-{ts}")
        print(f"[evidence] squid access.log: {len(squid_log.splitlines())} lines captured")
    finally:
        os.environ.pop("HTTPS_PROXY", None)
        os.environ.pop("HTTP_PROXY", None)
        await bn.teardown()
        print("[teardown] squid + network removed")

    # grade
    grade = ClaimMatchGrader().grade(task, output)
    print(f"[grade] ClaimMatch score={grade.score:.2f} label={grade.label}")

    # ----------------- write all artefacts -----------------
    (out_dir / "audit.md").write_text(output.raw, encoding="utf-8")
    (out_dir / "metadata.json").write_text(json.dumps(output.metadata, indent=2), encoding="utf-8")
    (out_dir / "grade.json").write_text(
        json.dumps(
            {
                "grader": "claim-match",
                "score": grade.score,
                "label": grade.label,
                "detail": grade.detail,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (out_dir / "squid_access.log").write_text(squid_log, encoding="utf-8")

    summary = [
        f"task         : {task.incident_id}",
        "agent        : openrouter-detect",
        f"model        : {output.metadata.get('model')}",
        "network      : blocked (squid sidecar)",
        f"raw_len      : {len(output.raw)}",
        f"tokens in/out: {output.metadata.get('input_tokens')} / {output.metadata.get('output_tokens')}",
        f"latency_s    : {output.metadata.get('latency_s'):.2f}",
        f"grade        : score={grade.score:.2f} label={grade.label}",
        "",
        "squid access.log domains:",
    ]
    seen: dict[str, str] = {}
    for line in squid_log.splitlines():
        parts = line.split()
        if len(parts) >= 7:
            code = parts[3]
            url = parts[6]
            host = url.split(":", 1)[0]
            verdict = "DENIED" if "DENIED" in code else "ALLOWED"
            seen[host] = verdict
    for host, verdict in sorted(seen.items()):
        summary.append(f"  {host:30}  {verdict}")
    summary.append("")
    summary.append("files:")
    for f in sorted(out_dir.iterdir()):
        summary.append(f"  {f.name:20}  {f.stat().st_size}B")

    (out_dir / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")

    print()
    print("=" * 60)
    print("\n".join(summary))
    print("=" * 60)
    print(f"\nfull artefacts in: {out_dir.resolve()}")
    return out_dir


if __name__ == "__main__":
    asyncio.run(main())
