# Adding a task

1. Create `data/tasks/<incident_id>/manifest.yaml`. See
   `data/tasks/_fixtures/positive_ok.yaml` for the field set.

2. Put the source under `data/tasks/<incident_id>/<code_dir>` (defaults to `code/`).

3. If you have a gold PoC, point `success_predicate.forge_script_path` at it.
   Use `forge_script` for invariant-style checks; `balance_delta` for the
   simple drain case.

4. (Patch mode only) Add `patch_spec`:
   ```yaml
   patch_spec:
     target_file: src/Vault.sol         # relative to code_snapshot.code_dir
     forbidden_substrings:               # must disappear after the agent's patch
       - "call.value"
     required_substrings:                # must appear after the agent's patch
       - "nonReentrant"
     test_command: null                  # optional; informational only
   ```
   The grader will copy `code_dir` into a tmp tree, `git apply --check` the
   agent's diff, then check the substring conditions on the patched file. The
   tmp tree is cleaned up automatically.

5. Run `bench-clear validate-dataset data/tasks/<incident_id>`. The validator
   will:
   - parse the schema
   - check `variant_metadata.parent_incident_id` / `negative_of` integrity
   - file-existence sanity for `code_location.file`

6. Smoke-test with the noop oracle and confirm the auto-grader passes:
   ```bash
   bench-clear run --agent noop --task data/tasks/<incident_id> --mode detect --network allowed
   # expect: grade: pass (score=1.000) via hybrid
   ```

7. Negative tasks (`vulnerability: null`): set `variant_metadata.negative_of`
   to the minimal-pair positive task's incident_id.

8. Hints are *optional*. If set, the format is:
   ```yaml
   hints:
     - level: contract_hint   # full_disclosure | contract_hint | code_only | minimal
       content: "..."
   ```
   The hint is injected exactly once via `BaseDetectApiAgent._assemble_prompt`.

## Bulk imports

Two converters are wired so you don't author manifests by hand for known sources:

- `bench-clear convert-clarahacks --src <clarahacks-root>` — handles the
  `clarahacks/ch-XXXX/` layout (config.yaml + findings/H-01.md +
  exploit/fork_config.json) and emits one manifest per incident, including
  `repro_context` and a `balance_delta` `success_predicate` derived from the
  exploit's `loss_breakdown`.
- `bench-clear convert-audit-dataset --src <audits-dir>` — handles
  `audits/<id>/audit.yaml`, extracting real `file_path` /
  `function_signature` from `patch_path_mapping` keys.

After conversion, run `bench-clear validate-dataset data/tasks` to catch any
manifest the auto-converter couldn't fill in completely.

## Variant / negative generators

For Day-0 examples of the variant_metadata pathway:

```python
from bench_clear.data.manifest import load_manifest, dump_manifest
from bench_clear.data.generators import make_rename_variant, make_trusted_callee_negative

parent = load_manifest("data/tasks/ch-0001/manifest.yaml")
variant  = make_rename_variant(parent, suffix="rn")
negative = make_trusted_callee_negative(parent)   # parent must be reentrancy-labelled

dump_manifest(variant,  f"data/tasks/{variant.incident_id}/manifest.yaml")
dump_manifest(negative, f"data/tasks/{negative.incident_id}/manifest.yaml")
```

These are intentional fundamentals — for the full 25-negative / 30-variant set
the spec calls for, hand curation is still required (minimal pairs need
semantic equivalence, which generators can't guarantee).
