---
title: "ADR 0002: Exact content fingerprints alongside summary fingerprints"
description: "Add a second, order-sensitive fingerprint that hashes raw values so callers can prove a batch is unchanged, while keeping the existing summary fingerprint for schema and distribution drift."
---

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** Maintainers
- **Supersedes:** None
- **Related:** [Roadmap](/adr/../roadmap/), [Artifacts and reproducibility](/artifacts/), [ADR 0001](/adr/0001-production-hardening-strategy/)

## Context

`fingerprint_dataframe()` hashes a frame's schema and summary statistics. It is
deliberately value-blind: two frames with the same row count, column dtypes, and
rounded statistics receive the same fingerprint even when individual cells
differ. That is the right contract for lineage and drift, but it cannot answer
the question `2.13.0` needs to answer: *is this the same data?*

Concretely, the summary fingerprint cannot detect:

- a value swap that preserves mean, standard deviation, minimum, and maximum;
- reordered rows;
- a dtype change that keeps the same Python-level values visible to the summary;
- changes in object columns whose cardinality stays constant.

An exact content fingerprint is needed to verify artifact inputs, reloaded data,
and cached batches. It must be deterministic, order-sensitive, dtype-aware, and
must not lose integer precision above `2**53`.

## Decision

1. **Add `content_fingerprint(frame, columns=None, *, include_index=False)`.**
   It returns a hex SHA-256 over an explicit canonical encoding of the frame.
2. **Hash values, not just statistics.** The encoding includes a format tag, row
   count, column count, column names, dtypes, and every value in row order.
   Column order and row order therefore participate in the hash.
3. **Canonicalize only what must be canonical.**
   - Missing values (`None`, `NaN`, `pd.NA`, `NaT`) share one null sentinel.
   - Float NaN bit patterns are normalized; `-0.0` and `0.0` remain distinct.
   - Integers are hashed as decimal text at full width, so `2**53` and
     `2**53 + 1` differ.
   - Fixed-width numeric, boolean, datetime, and timedelta columns hash raw
     little-endian bytes; timezone-aware datetimes hash their UTC instant plus
     the dtype string.
   - Categoricals hash codes plus orderedness plus category values.
   - Object and string columns hash a type-tagged, length-prefixed scalar
     encoding, falling back to `module.qualname:value` for unknown types.
4. **Exclude the index by default.** Row labels are often an artifact of chunking
   or concatenation, so index hashing is opt-in via `include_index=True`. The
   default matches `fingerprint_dataframe()`.
5. **Add `assert_content_stable(frame, expected, *, name="frame")`.** It mirrors
   `assert_schema_stable()` but compares content fingerprints.
6. **Keep the summary fingerprint.** The two functions are complementary, not
   replacements; `fingerprint_dataframe()` stays value-blind and cheap.
7. **Document the trust boundary.** A content fingerprint is a checksum, not a
   signature or an anonymization scheme. Low-entropy data can be brute-forced
   from it, so it must not be published for secret data.

## Consequences

### Positive

- Callers can prove a batch, artifact input, or reloaded frame is unchanged.
- Integer precision above `2**53`, nulls, dtypes, and row order are covered.
- The existing public API and the meaning of `fingerprint_dataframe()` are
  unchanged.

### Negative

- Hashing raw values is slower than hashing statistics, especially for object
  columns; it is an explicit integrity check, not a per-transform cost.
- The canonical encoding becomes a compatibility surface. The `udc-content-v1`
  format tag makes any future change explicit rather than silent.

### Neutral

- No new runtime dependency is required; the encoder uses `hashlib`, `struct`,
  NumPy, and pandas only.
- Artifact manifests continue to embed the summary fingerprint by default.
  Wiring the content fingerprint into manifests and artifact verification is the
  next `2.13.0` item.
