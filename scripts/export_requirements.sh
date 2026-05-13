#!/usr/bin/env bash
# Regenerate pip-installable requirements files from pyproject.toml.
# Run after editing dependencies in pyproject.toml.
#
# Output is *universal across OSes* — uv emits `; sys_platform == '...'`
# markers so pip on Linux/macOS/Windows will install the right subset
# automatically. The only environmental constraint is Python >= 3.12
# (from pyproject.toml `requires-python`); make sure your target env
# meets that.
set -euo pipefail
cd "$(dirname "$0")/.."

uv export --format requirements-txt --no-hashes --no-emit-project --no-dev \
  > requirements.txt
uv export --format requirements-txt --no-hashes --no-emit-project --extra dev \
  > requirements-dev.txt

echo "wrote requirements.txt ($(wc -l < requirements.txt) lines)"
echo "wrote requirements-dev.txt ($(wc -l < requirements-dev.txt) lines)"
echo "verify cross-OS markers:"
grep -c "sys_platform" requirements.txt | xargs -I {} echo "  sys_platform-gated lines: {}"
