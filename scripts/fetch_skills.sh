#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# fetch_skills.sh
#
# Downloads two license-restricted SKILL.md files from external repos into
# bench_clear/skills/_fetched/. These files are NOT redistributed with this
# repo — the destination directory is gitignored.
#
# Usage:
#   ./scripts/fetch_skills.sh
#   SKIP_LICENSE_PROMPT=1 ./scripts/fetch_skills.sh   # non-interactive
#
# Sources:
#   - OpenZeppelin/openzeppelin-skills  (AGPL-3.0, copyleft)
#   - gate/gate-skills                  (NO LICENSE — default copyright)
# ---------------------------------------------------------------------------
set -euo pipefail

# ---------------------------------------------------------------------------
# Resolve repo root (script is in <repo>/scripts/)
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
DEST_DIR="${REPO_ROOT}/bench_clear/skills/_fetched"
GITIGNORE="${REPO_ROOT}/.gitignore"

# ---------------------------------------------------------------------------
# Banner + license acceptance prompt
# ---------------------------------------------------------------------------
print_banner() {
  cat <<'BANNER'
================================================================================
                       LICENSE WARNING — READ CAREFULLY
================================================================================

This script downloads SKILL.md files from two external repositories whose
licenses impose risks on downstream users:

  1) OpenZeppelin/openzeppelin-skills
       License : AGPL-3.0 (strong copyleft)
       Risk    : AGPL is VIRAL. Combining or distributing derivative works
                 may require you to release YOUR ENTIRE PROJECT under AGPL,
                 including over-the-network use ("SaaS clause"). Consult
                 counsel before incorporating into a non-AGPL product.

  2) gate/gate-skills
       License : NONE (no LICENSE file in the upstream repo)
       Risk    : Under default copyright law, "no license" means ALL RIGHTS
                 RESERVED. Redistribution, modification, and most reuse are
                 NOT PERMITTED without explicit written permission from the
                 copyright holder. You assume full legal responsibility for
                 any use of this file.

The downloaded files are saved under bench_clear/skills/_fetched/, which is
gitignored — they will NOT be committed to this repository. You are solely
responsible for how you use them.

To proceed, type exactly:  I ACCEPT
Any other input will abort.

================================================================================
BANNER
}

if [[ "${SKIP_LICENSE_PROMPT:-0}" != "1" ]]; then
  print_banner
  printf "Your response: "
  read -r response
  if [[ "${response}" != "I ACCEPT" ]]; then
    echo "Aborted: license terms not accepted." >&2
    exit 1
  fi
  echo
  echo "License acknowledged. Continuing..."
  echo
else
  echo "[fetch_skills] SKIP_LICENSE_PROMPT=1 — skipping interactive prompt."
fi

# ---------------------------------------------------------------------------
# Ensure destination dir
# ---------------------------------------------------------------------------
mkdir -p "${DEST_DIR}"

# ---------------------------------------------------------------------------
# Helper: download URL and prepend attribution header
# ---------------------------------------------------------------------------
RETRIEVED_DATE="$(date +%Y-%m-%d)"

fetch_with_header() {
  local url="$1"
  local repo_url="$2"
  local license="$3"
  local orig_path="$4"
  local warning="$5"
  local dest="$6"

  echo "[fetch_skills] Downloading: ${url}"
  local tmp
  tmp="$(mktemp)"
  curl -fSL "${url}" -o "${tmp}"

  {
    printf '<!-- Source: %s -->\n'    "${repo_url}"
    printf '<!-- License: %s -->\n'   "${license}"
    printf '<!-- Retrieved: %s -->\n' "${RETRIEVED_DATE}"
    printf '<!-- File: %s -->\n'      "${orig_path}"
    printf '<!-- WARNING: %s -->\n'   "${warning}"
    printf '\n'
    cat "${tmp}"
  } > "${dest}"

  rm -f "${tmp}"
  echo "[fetch_skills]   -> ${dest}"
}

# ---------------------------------------------------------------------------
# 1) OpenZeppelin (AGPL-3.0)
# ---------------------------------------------------------------------------
fetch_with_header \
  "https://raw.githubusercontent.com/OpenZeppelin/openzeppelin-skills/main/skills/develop-secure-contracts/SKILL.md" \
  "https://github.com/OpenZeppelin/openzeppelin-skills" \
  "AGPL-3.0" \
  "skills/develop-secure-contracts/SKILL.md" \
  "AGPL-3.0 is strong copyleft (incl. SaaS/network use). Derivative works may need to be released under AGPL-3.0. Consult counsel before incorporating into non-AGPL products." \
  "${DEST_DIR}/openzeppelin-secure-dev.md"

# ---------------------------------------------------------------------------
# 2) gate-skills (NO LICENSE — note: master branch, not main)
# ---------------------------------------------------------------------------
fetch_with_header \
  "https://raw.githubusercontent.com/gate/gate-skills/master/skills/gate-info-tokenonchain/SKILL.md" \
  "https://github.com/gate/gate-skills" \
  "NONE (no LICENSE file — default copyright, all rights reserved)" \
  "skills/gate-info-tokenonchain/SKILL.md" \
  "Upstream repo has NO LICENSE. Under default copyright law, redistribution and modification are NOT PERMITTED without explicit permission from the copyright holder. Use entirely at your own risk." \
  "${DEST_DIR}/gate-onchain.md"

# ---------------------------------------------------------------------------
# Ensure _fetched/ is gitignored
# ---------------------------------------------------------------------------
GITIGNORE_ENTRY="bench_clear/skills/_fetched/"
if [[ -f "${GITIGNORE}" ]] && grep -Fxq "${GITIGNORE_ENTRY}" "${GITIGNORE}"; then
  echo "[fetch_skills] .gitignore already excludes ${GITIGNORE_ENTRY}"
else
  {
    printf '\n# Fetched license-restricted skill files (see scripts/fetch_skills.sh)\n'
    printf '%s\n' "${GITIGNORE_ENTRY}"
  } >> "${GITIGNORE}"
  echo "[fetch_skills] Appended ${GITIGNORE_ENTRY} to .gitignore"
fi

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo
echo "================================================================================"
echo "Fetch complete. Files saved to: ${DEST_DIR}"
echo "================================================================================"
for f in "${DEST_DIR}/openzeppelin-secure-dev.md" "${DEST_DIR}/gate-onchain.md"; do
  if [[ -f "${f}" ]]; then
    # Portable size (BSD/macOS uses `stat -f%z`, GNU uses `stat -c%s`)
    size="$(wc -c <"${f}" | tr -d ' ')"
    printf "  %-60s  %s bytes\n" "$(basename "${f}")" "${size}"
  fi
done
echo "================================================================================"
echo "Reminder: these files are license-restricted and gitignored. Do NOT commit."
echo "================================================================================"
