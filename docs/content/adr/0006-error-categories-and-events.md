---
title: "ADR 0006: Stable error categories and structured log events"
description: "Public exceptions expose a category attribute and notable events carry a data_cleaner payload, so operators can branch on stable identifiers instead of parsing messages."
---

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** Maintainers
- **Supersedes:** None
- **Related:** [Production guide](/production/), [Artifacts](/artifacts/), [ADR 0005](/adr/0005-artifact-integrity/)

## Context

Production handlers need to distinguish failure kinds: a contract written by a
newer release is not the same as an artifact whose metadata was modified, and a
retry policy may differ for each. Before this change, callers had to match
exception message text, and logs were prose-only. Both are brittle across patch
releases and awkward to feed into a log aggregator.

## Decision

1. **A `DataCleanerError` base class exposes a class-level `category` string.**
   Subclasses set it once; instances inherit it.
2. **Existing base classes are preserved**: `ContractVersionError` and
   `IngestionError` remain `ValueError`s, and `ArtifactCompatibilityError` remains
   a `RuntimeError`. No caller's `except` clause changes behavior.
3. **Categories are part of the public contract**: `contract_version`,
   `artifact`, `artifact_compatibility`, `artifact_integrity`, `ingestion`, and
   `data_cleaner` for the base class.
4. **Notable events are logged through a small helper** that attaches
   `{"event": ..., **fields}` to `record.data_cleaner` on the standard log
   record. Event names are dotted and stable: `cleaner.fitted`,
   `contract.drift_detected`, `transform.unexpected_columns`,
   `artifact.*`, `numeric.*`, `ingestion.issues`.
5. **Event fields are JSON-friendly and non-sensitive**: column names, counts,
   versions, booleans. Raw cell values are never included.

## Consequences

### Positive

- Handlers branch with `exc.category == "artifact_integrity"` instead of
  substring matching.
- A JSON log formatter can key on `record.data_cleaner["event"]`, making alerts
  and dashboards independent of message wording.
- The error hierarchy documents itself through the category table in the
  production guide.

### Negative

- Category strings and event names become a compatibility surface: renaming one
  is a breaking change and needs a deprecation path.
- New events must be documented and kept free of sensitive fields.
- The `data_cleaner` attribute only exists on records the library emits;
  formatters must use `getattr(record, "data_cleaner", {})`.

### Neutral

- No new dependency: the helper wraps the standard `logging` module.
- Messages remain human-readable; the payload is additive.

## Verification

- `test_error_categories_are_stable` pins the category strings and the legacy
  `ValueError` / `RuntimeError` bases.
- `test_structured_logging_carries_a_stable_event` asserts
  `transform.unexpected_columns` appears in `record.data_cleaner`.
- `test_artifact_without_integrity_warns` covers the warning path for
  pre-digest artifacts.
