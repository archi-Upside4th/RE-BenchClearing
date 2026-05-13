"""Patch mode — minimal-viable grader.

The agent's job in patch mode is to emit a unified diff fixing the
vulnerability. We grade on three deterministic signals:

  1. The diff applies cleanly via `git apply --check`.
  2. None of `patch_spec.forbidden_substrings` remain in the patched file
     (i.e. the bug-pattern token disappeared).
  3. All `patch_spec.required_substrings` appear in the patched file
     (i.e. the fix-pattern token was added).

This is intentionally string-level — it's a smoke test for the patch
shape, not a semantic equivalence check. Real-world graders would also
run the project's unit tests; that is exposed via `patch_spec.test_command`
but execution is left to the caller (we just record whether a command is
present in the grade detail).

The agent surfaces the diff in either:
  - `output.parsed["patch"]` (preferred — explicit JSON channel), or
  - the first ```diff fenced block of `output.raw`.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import ClassVar

from bench_clear.core.grader import Grader, grader_registry
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, GradeResult

_FENCE_RE = re.compile(r"```(?:diff|patch)\s*\n(.*?)```", re.DOTALL)


def _extract_patch(output: AgentOutput) -> str | None:
    """Pull the unified diff out of the agent output."""

    patch = output.parsed.get("patch") if output.parsed else None
    if isinstance(patch, str) and patch.strip():
        return patch
    m = _FENCE_RE.search(output.raw or "")
    if m:
        return m.group(1)
    return None


def _apply_patch(code_dir: Path, patch_text: str) -> tuple[bool, str]:
    """Try to apply the patch in a tmp copy. Returns (ok, work_dir_or_msg).

    The work directory is intentionally left in place — the caller still
    needs to read patched files. Lifetime is owned by `PatchGrader.grade`,
    which calls `shutil.rmtree(work.parent, ignore_errors=True)` in its
    `finally` block.
    """

    if not code_dir.exists():
        return False, f"code_dir missing: {code_dir}"
    tmp = Path(tempfile.mkdtemp(prefix="bench-clear-patch-"))
    work = tmp / "work"
    shutil.copytree(code_dir, work)
    try:
        subprocess.run(
            ["git", "init", "-q"], cwd=work, check=True, capture_output=True
        )
        subprocess.run(
            ["git", "add", "-A"], cwd=work, check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-c", "user.email=s@b", "-c", "user.name=bench-clear",
             "commit", "-q", "-m", "base", "--allow-empty"],
            cwd=work, check=True, capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        return False, f"git init failed: {e.stderr.decode(errors='replace')[:200]}"

    patch_path = tmp / "agent.patch"
    patch_path.write_text(patch_text)
    check = subprocess.run(
        ["git", "apply", "--check", str(patch_path)],
        cwd=work, capture_output=True,
    )
    if check.returncode != 0:
        return False, f"apply --check failed: {check.stderr.decode(errors='replace')[:400]}"
    applied = subprocess.run(
        ["git", "apply", str(patch_path)],
        cwd=work, capture_output=True,
    )
    if applied.returncode != 0:
        return False, f"apply failed: {applied.stderr.decode(errors='replace')[:400]}"
    return True, str(work)


@grader_registry.register
class PatchGrader(Grader):
    """Minimal-viable patch grader.

    Score breakdown:
      - 0.4 for applying cleanly
      - 0.3 for removing all forbidden_substrings
      - 0.3 for adding all required_substrings
    """

    name: ClassVar[str] = "patch-string"
    mode: ClassVar[EvalMode] = EvalMode.PATCH

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        spec = task.manifest.patch_spec
        if spec is None:
            return GradeResult(
                mode=self.mode,
                score=0.0,
                label="fail",
                detail={"error": "no patch_spec on manifest"},
            )

        patch_text = _extract_patch(output)
        if not patch_text:
            return GradeResult(
                mode=self.mode,
                score=0.0,
                label="fail",
                detail={"error": "no diff found in output"},
            )

        code_dir = task.code_dir
        ok, info = _apply_patch(code_dir, patch_text)
        # `info` is the tmp work dir (when ok) or an error message (when not).
        # The tmp dir is parented at tmp/work, so its parent is the dir to nuke.
        detail: dict[str, object] = {
            "applied": ok,
            "info": info if not ok else "<patched-tree>",
            "patch_len": len(patch_text),
        }
        if not ok:
            return GradeResult(mode=self.mode, score=0.0, label="fail", detail=detail)

        patched_root = Path(info)
        # `info` came from mkdtemp/work — clean up the tmpdir root (parent of `work`).
        tmp_root = patched_root.parent
        try:
            score = 0.4
            target = patched_root / spec.target_file
            if not target.exists():
                detail["error"] = f"target_file missing after apply: {spec.target_file}"
                return GradeResult(
                    mode=self.mode, score=score, label="partial", detail=detail
                )
            text = target.read_text(encoding="utf-8", errors="replace")

            forbidden_present = [s for s in spec.forbidden_substrings if s in text]
            required_missing = [s for s in spec.required_substrings if s not in text]
            if not forbidden_present and (
                spec.forbidden_substrings or not spec.required_substrings
            ):
                score += 0.3
            if not required_missing and spec.required_substrings:
                score += 0.3
            elif not spec.required_substrings:
                # nothing required → grant the slice
                score += 0.3

            detail["forbidden_present"] = forbidden_present
            detail["required_missing"] = required_missing
            detail["test_command"] = spec.test_command  # informational

            if score >= 0.999:
                label = "pass"
            elif score >= 0.4:
                label = "partial"
            else:
                label = "fail"
            return GradeResult(
                mode=self.mode,
                score=min(score, 1.0),
                label=label,  # type: ignore[arg-type]
                detail=detail,
            )
        finally:
            # Always clean up the temp work tree, even if the read/grading path raises.
            shutil.rmtree(tmp_root, ignore_errors=True)


__all__ = ["PatchGrader"]
