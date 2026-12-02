---
title: "ADR 0003: Inferred contracts record the observed input kind"
description: "Keep the declared role for cleaning, but store the dtype the column actually arrived with at fit time so contract checks on raw input do not report legitimate date-like text as drift."
---

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** Maintainers
- **Supersedes:** None
- **Related:** [Contracts](/contracts/), [Roadmap](/roadmap/), [ADR 0001](/adr/0001-production-hardening-strategy/)

## Context

`DataContract.infer_from()` read the configured role first and stored the
role-derived kind in `ColumnSpec.dtype`:

```python
kind = _ROLE_TO_KIND.get(role) if role else _series_kind(series)
```

For a column declared through `CleanerConfig.datetime_columns` whose training
values were date-like text, the contract therefore claimed `datetime` while the
training frame held strings. Contract checks run on the raw inference frame,
before coercion, so every `transform_with_report()` call reported a
false-positive `dtype_change` (`datetime` to `categorical`) even when the batch
was identical to the training data. The cleaned output was correct; the drift
report was not.

## Decision

1. **`infer_from()` records the kind the column actually arrived as** in
   `ColumnSpec.dtype`, while keeping the declared `role` for cleaning behavior.
2. **`DataContract.check()` prefers an explicit `dtype` over the role-derived
   kind** when deciding what input to expect. An explicit `dtype` describes the
   input the contract accepts; the role describes how the cleaner treats the
   column afterwards.
3. **Manual contracts without `dtype` keep working unchanged**, because the role
   still supplies the expected kind.
4. **No tolerance is added for arbitrary text.** A column trained on real
   timestamps still reports `dtype_change` if a later batch arrives as text;
   only the kind observed at fit time is accepted.

## Consequences

### Positive

- Declaring `datetime_columns` no longer produces a permanent `dtype_change`
  finding when the source data is text, which is the common case for CSV input.
- The stored contract describes the training data truthfully, so artifacts and
  audit reports show both the semantic role and the accepted input kind.
- The same correction covers configured numeric columns that arrive as text.

### Negative

- `ColumnSpec.dtype` no longer always echoes the role kind. Code that assumed
  `dtype` is derived from `role` must read `role` for intent and `dtype` for the
  observed input shape.
- Contracts serialized by earlier versions that recorded the role kind cannot be
  repaired automatically; refitting produces the corrected contract.

### Neutral

- No public function signature changes and no new runtime dependency.
- Artifact compatibility is unchanged: the existing `dtype` field now carries
  the observed kind.

## Verification

- `test_datetime_column_declared_as_text_reports_no_dtype_drift` fits on text,
  asserts the spec keeps `role="datetime"` and `dtype="categorical"`, and checks
  that `transform_with_report()` returns no `dtype_change` finding.
- `test_inferred_contract_still_reports_a_real_dtype_change` keeps the drift
  check honest by fitting on numeric values and transforming text.
