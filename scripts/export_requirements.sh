#!/usr/bin/env bash
# Regenerate pip-installable requirements files from pyproject.toml.
# Run after editing dependencies in pyproject.toml.
set -euo pipefail
cd "$(dirname "$0")/.."

uv export --format requirements-txt --no-hashes --no-emit-project --no-dev \
  > requirements.txt
uv export --format requirements-txt --no-hashes --no-emit-project --extra dev \
  > requirements-dev.txt

echo "wrote requirements.txt ($(wc -l < requirements.txt) lines)"
echo "wrote requirements-dev.txt ($(wc -l < requirements-dev.txt) lines)"
