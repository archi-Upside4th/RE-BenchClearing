# Adding a task

1. Create `data/tasks/<incident_id>/manifest.yaml`. See
   `data/tasks/_fixtures/positive_ok.yaml` for the field set.

2. Put the source under `data/tasks/<incident_id>/<code_dir>` (defaults to `code/`).

3. If you have a gold PoC, point `success_predicate.forge_script_path` at it.
   Use `forge_script` for invariant-style checks; `balance_delta` for the
   simple drain case.

4. Run `secbench validate-dataset data/tasks/<incident_id>`. The validator
   will:
   - parse the schema
   - run the noop agent + ClaimMatchGrader and expect a perfect score
   - check `variant_metadata.parent_incident_id` / `negative_of` integrity
   - file-existence sanity for `code_location.file`

5. Negative tasks (`vulnerability: null`): set `variant_metadata.negative_of`
   to the minimal-pair positive task's incident_id.

6. Hints are *optional*. If set, the format is:

```yaml
hints:
  - level: contract_hint   # full_disclosure | contract_hint | code_only | minimal
    content: "..."
```

The hint is injected exactly once via `BaseDetectApiAgent._assemble_prompt`.
