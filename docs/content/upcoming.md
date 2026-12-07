---
title: "Upcoming"
description: "The full plan, checklists, and release gates are in the roadmap. The decision to prioritise hardening over new features is recorded in ADR 0001."
---

<p class="lead">Universal Data Cleaner is built in scoped, verified releases. This page records what ships next, the order of the production-hardening work, and what is intentionally out of scope.</p>

The full plan, checklists, and release gates are in the
[roadmap](https://github.com/devlprkhan/universal-data-cleaner/blob/main/ROADMAP.md).
The decision to prioritise hardening over new features is recorded in
[ADR 0001](/adr/0001-production-hardening-strategy/).

## Current focus

No release is in flight. `2.14.0` shipped on 2026-12-08 with verified PyPI and
GitHub provenance. `3.0.0` remains conditional on work that requires a breaking
change; two Phase 5 follow-ups stay open: test coverage reporting for critical
modules, and pinning GitHub Actions by commit SHA.

`2.13.0` shipped on 2026-12-02 with verified PyPI and GitHub provenance. `2.12.0`
shipped on 2026-11-23; its PyPI and GitHub provenance was verified on 2026-12-02,
and a clean install from PyPI works. `2.11.0` shipped on 2026-11-13 with
provenance for both the wheel and the sdist. `2.10.0` shipped the same way on
2026-11-12. `2.9.1` was the first attested release. `2.9.0` predates the
attestation workflow, so it correctly has no provenance.

## Version sequence

| Version | Theme | Status |
| --- | --- | --- |
| `2.10.0` | Production correctness | Shipped |
| `2.11.0` | Large data and performance | Shipped |
| `2.12.0` | Validation and statistical drift | Shipped |
| `2.13.0` | Reproducibility and operations | Shipped |
| `2.14.0` | Testing and security | Shipped |
| `3.0.0` | Ecosystem readiness | Conditional |

## `2.14.0` — Testing and security

Shipped on 2026-12-08. This release hardens what is already shipped:

- Hypothesis property tests over generated frames, values, column names, and
  train/test splits, plus fuzz tests for malformed CSV input;
- duplicate-column and duplicate-index cases, unusual pandas dtypes, and
  timezone, daylight-saving, and ambiguous-datetime coverage;
- serialization corruption and interrupted-write tests;
- a documented scikit-learn compatibility contract with estimator checks and
  deliberate differences ([scikit-learn compatibility](/sklearn-compatibility/));
- Linux, macOS, and Windows CI, plus a `security` job that checks the lockfile
  and audits runtime dependencies with `pip-audit`;
- fixes: non-string column names are rejected early with `TypeError`, mixed
  timezone offsets fall back to UTC, and tz-aware content fingerprints hash the
  UTC instant.

## `2.13.0` — Reproducibility and operations

Shipped on 2026-12-02. This release is scoped to making a fitted cleaner and its
artifacts verifiable long after the batch that produced them:

- explicit contract versions, with documented and tested migration rules
  (`CONTRACT_VERSION`, `ContractVersionError`);
- an exact content-integrity fingerprint that complements the existing
  schema-and-statistics summary fingerprint (`content_fingerprint()` and
  `assert_content_stable()`);
- artifact integrity verification on load (`ArtifactIntegrityError`);
- structured logging with stable, documented error categories
  (`record.data_cleaner`, `DataCleanerError.category`);
- documented serving and scheduled batch-processing patterns
  ([Serving and batch jobs](/serving/)).

Already shipped early, and tracked here only for the phase record: the
`JsonlReportSink` report-sink interface and JSON Lines reference implementation
(`2.12.0`), aggregated batch reports (`2.11.0`), and atomic, runtime-compatible
artifact persistence (`2.10.0`).

## `2.12.0` — Validation and statistical drift

The `2.12.0` release closes the validation and quality-engineering phase:

- `col()` conditions, `row_rule()`, `conditional()`, `grouped()`,
  `unique_combination()`, and `sum_equals()` for cross-column, scoped, grouped,
  and arithmetic rules;
- the public `Validatable` protocol, so custom rules mix with built-in
  expectations in one `validate()` call;
- `DriftProfile`, `DriftPolicy`, and `compare_distributions()` with PSI,
  Wasserstein distance, missingness deltas, category deltas, and an `other`
  bucket for levels outside the retained reference categories;
- `ValidationReport.diagnose()` and `RowDiagnostics` for bounded failing-row
  samples that omit cell values by default;
- `JsonlReportSink` for append-only batch history and reproducible drift
  comparisons against a stored reference.

The guide is [Statistical drift](/drift/); rule and diagnostic examples are in
[Validation, joins & dedup](/validation-joins/).

## `2.11.0` — Large data and performance

The `2.11.0` release made scale behavior measurable and testable:

- a seeded, subprocess-isolated benchmark suite covering ingestion, fit,
  transform, chunked transform, reporting, and validation;
- runtime and peak memory reported separately for 100K, 1M, and 2M rows across
  narrow, wide, and high-cardinality frames;
- `transform_chunks()` and `combine_drift_reports()` for bounded-memory batch
  jobs with one aggregated `TransformReport`;
- optional Parquet ingestion through `read_parquet_safe()` and
  `iter_parquet_safe()`;
- removal of an unnecessary input deep copy in `transform()`;
- a documented supported workload in
  [Performance and large data](/performance/), derived from the committed
  reference run.

## `2.10.0` — Production correctness

The `2.10.0` release fixed the highest-risk gaps in the existing surface:

- concurrency-safe transformation reporting, so parallel batches cannot
  overwrite each other's drift reports;
- numeric precision detection and explicit policies, with preserved integer
  dtypes where safe;
- atomic artifact saves and runtime dependency compatibility enforcement;
- bounded or disk-backed cross-chunk uniqueness tracking;
- aggregated chunk reports and documented streaming semantics;
- post-publication provenance verification as a release gate.

No new cleaning primitive was added in this phase.

## Later phases

- **Validation integrations:** optional Pandera and Evidently adapters. The core
  validation protocol, rules, and drift metrics ship in `2.12.0`.
- **Ecosystem readiness:** migration guides, reviewed examples, benchmark
  datasets, case studies, and additional maintainers.

## Recently shipped

| Version | Theme | Status |
| --- | --- | --- |
| `2.14.0` | Testing and security: property/fuzz tests, dtype and timezone edge cases, serialization corruption, sklearn compatibility, cross-platform CI, dependency audit | Shipped |
| `2.13.0` | Reproducibility and operations: versioned contracts, content fingerprints, artifact integrity, structured logging, serving guide | Shipped |
| `2.12.0` | Validation and statistical drift: rules, PSI/Wasserstein drift, row diagnostics, JSON Lines history | Shipped |
| `2.11.0` | Large data and performance: chunked transforms, Parquet, benchmark suite | Shipped |
| `2.10.0` | Production correctness: concurrency-safe reports, precision policies, atomic artifacts, chunked uniqueness | Shipped |
| `2.9.1` | Ship merged hardening; prove PyPI and GitHub provenance | Shipped |
| `2.9.0` | Reliability hardening across contracts, joins, artifacts, clipping, ingestion, and API docs | Shipped |
| `2.8.0` | Excel ingestion on the same `IngestionReport` model | Shipped |
| `2.7.0` | One batch report: `CleanerReport` and the `data-cleaner audit` CLI | Shipped |
| `2.6.0` | Safe CSV ingestion with contract-driven coercion and an audit report | Shipped |
| `2.5.0` | Train/test split and leakage audit | Shipped |
| `2.4.0` | Expectations, join diagnostics, integrity, and audited dedup | Shipped |

## What we are not building

These are explicit non-goals, not a backlog:

- an orchestrator or scheduler;
- a data-observability platform;
- a governance or ownership system;
- a distributed compute engine or a new dataframe engine;
- an auto-ML tool that chooses business rules for you;
- a replacement for dbt, Great Expectations, Soda, Pandera, or OpenRefine.

Integrate with established tools through optional extras and report sinks rather
than rebuilding them.

## How priorities are chosen

A change moves up when it does at least one of these:

1. Prevents silent data corruption, leakage, or schema drift.
2. Makes a learned or configured decision inspectable and reproducible.
3. Improves behaviour under production conditions: concurrency, memory,
   precision, failure, or scale.
4. Makes a release or artifact verifiable.
5. Keeps the core dependency-light and the public API backwards compatible.

A change moves down or out when it expands into orchestration, observability,
distributed compute, or enterprise governance.
