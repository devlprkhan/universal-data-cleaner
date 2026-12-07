---
title: "ADR 0007: Testing and supply-chain gates"
description: "Property-based and fuzz tests, a cross-platform CI matrix, and a runtime dependency audit become required checks."
---

- **Status:** Accepted
- **Date:** 2026-12-08
- **Deciders:** Maintainers
- **Supersedes:** None
- **Related:** [scikit-learn compatibility](/sklearn-compatibility/), [Production guide](/production/), [CI workflow](https://github.com/devlprkhan/universal-data-cleaner/blob/main/.github/workflows/ci.yml)

## Context

The library's promise is that it behaves predictably on unfamiliar, messy data.
Hand-written examples cover the documented cases, but they cannot enumerate the
shape of adversarial input: duplicate labels, unusual dtypes, timezone and DST
boundaries, malformed CSVs, or a file interrupted mid-write. The suite also ran
only on Linux, and nothing audited the dependencies that ship in the wheel.

## Decision

1. **Property-based tests** use Hypothesis to assert invariants over generated
   frames: no input mutation, row-count preservation, deterministic transforms,
   no learning during `transform`, and fingerprint sensitivity to values, dtypes,
   column order, and row order.
2. **Fuzz tests** feed arbitrary CSV-ish text to `read_csv_safe` and require
   either a frame or a documented user-facing error. They never allow an
   unexpected exception type.
3. **Edge-case tests** cover duplicate columns and indexes, nullable and unusual
   dtypes, category order, timezone-aware datetimes, DST transitions, mixed
   offsets, all-missing columns, empty batches, and non-string column names.
4. **Serialization tests** cover zero-byte, random, truncated, and tampered
   artifacts, malformed manifests, interrupted writes, failed atomic replaces,
   and malformed contract payloads.
5. **scikit-learn compatibility** is enforced through a focused contract test
   rather than the full `check_estimator` suite, which assumes NumPy input. The
   deliberate differences are documented in
   [scikit-learn compatibility](/sklearn-compatibility/).
6. **CI runs the suite on Linux, macOS, and Windows**, in addition to the
   existing Python and dependency matrix.
7. **A `security` job** verifies `uv.lock` is current, installs the project into
   a clean runtime environment, and audits it with `pip-audit`. Dependabot
   continues to review dependency updates.

## Consequences

### Positive

- Regressions in invariants are found by shrinking counterexamples, not by
  guessing new examples.
- Timezone, dtype, and corruption bugs are caught before release.
- The supported platforms in the classifier are actually tested.
- A vulnerable runtime dependency fails CI instead of reaching PyPI.

### Negative

- Hypothesis adds a development dependency and some runtime to CI.
- Property tests can be flaky if they depend on time or randomness; all
  strategies are deterministic and settings use a fixed example budget.
- `pip-audit` findings in transitive dependencies may require a lock update or an
  explicit, documented exception.
- The cross-platform matrix increases CI minutes.

### Neutral

- The full `check_estimator` suite remains unrun by design; the documented
  differences table is the compatibility contract.
- `pip-audit` audits the installed runtime environment, not development tools.
- GitHub's dependency-review action is not used because the repository's
  dependency graph is disabled; the lockfile check, `pip-audit`, and Dependabot
  cover dependency risk instead.

## Verification

- `tests/test_property_based.py`, `tests/test_edge_cases.py`,
  `tests/test_serialization_robustness.py`, and `tests/test_sklearn_compat.py`
  pass on every CI leg.
- `ci-success` requires `cross-platform` and `security`.
- `uv lock --check` fails when the lockfile and `pyproject.toml` disagree.
