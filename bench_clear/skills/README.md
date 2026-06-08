# bench_clear/skills

Audit-methodology SKILL.md files vendored from published auditor-skill repos,
one per repo. Committed files carry an HTML-comment attribution header above the
upstream content. Suite repos (multiple SKILL.md) are concatenated into one
methodology doc; single-skill repos keep their SKILL.md verbatim.

The 4-cell matrix injects ONE of these via `--skill <path>` (Cell 2 / Cell 4).

## Committed skills (permissive licenses)

| File | Source repo | License | Contents |
|---|---|---|---|
| `pashov-solidity-auditor.md` | github.com/pashov/skills | MIT | `solidity-auditor/SKILL.md` |
| `shuvonsec-web3-methodology.md` | github.com/shuvonsec/web3-bug-bounty-hunting-ai-skills | MIT | web3 methodology |
| `trailofbits-secure-contracts.md` | github.com/trailofbits/skills | CC-BY-SA-4.0 | `building-secure-contracts` + `entry-point-analyzer` (concat) |
| `quillshield-sc-audit.md` | github.com/quillai-network/quillshield_skills | MIT | 11 SC-security skills (concat) |

## Not committed — fetch on demand

OpenZeppelin's skill is AGPL-3.0 (strong copyleft, gates redistribution), so it
is NOT committed. Run `scripts/fetch_skills.sh` (or
`SKIP_LICENSE_PROMPT=1 scripts/fetch_skills.sh`) to pull it into `_fetched/`
(gitignored — do not commit):

- **OpenZeppelin** — `github.com/OpenZeppelin/openzeppelin-skills`, AGPL-3.0
  → `_fetched/openzeppelin-secure-dev.md` (`skills/develop-secure-contracts/SKILL.md`)
