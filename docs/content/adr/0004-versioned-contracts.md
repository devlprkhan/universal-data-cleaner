---
title: "ADR 0004: Versioned contracts with explicit migrations"
description: "Serialized contracts carry a version so a reader can migrate older payloads and refuse payloads from a newer release instead of silently misreading them."
---

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** Maintainers
- **Supersedes:** None
- **Related:** [Contracts](/contracts/), [Artifacts](/artifacts/), [ADR 0001](/adr/0001-production-hardening-strategy/)

## Context

Contracts are a public serialization format: teams commit `contract.json` next to
a model and read it months later. As fields were added, the JSON shape drifted
without any marker. A reader could not tell whether a missing key meant "older
writer" or "corrupt file", and a newer writer's payload could be read by an older
release and silently lose information.

## Decision

1. **Every serialized contract carries an explicit `version` integer.** The
   current version is exported as `CONTRACT_VERSION` and is `1`.
2. **Reading is migration-based.** `DataContract.from_dict()` and
   `from_json()` run the payload through a small ordered migration table keyed by
   version, so a payload written by any supported older release becomes a current
   object in memory.
3. **Forward versions fail loudly.** A payload whose version is newer than
   `CONTRACT_VERSION` raises `ContractVersionError` (a `ValueError`) with the
   stable category `contract_version`.
4. **Payloads without a version are treated as version `0`** — the
   pre-versioning shape — and migrated like any other older payload. A
   non-integer, negative, or otherwise uninmigratable version raises
   `ContractVersionError`.
5. **This version tracks the JSON shape, not the package.** The artifact format
   version and `__version__` remain independent.

## Consequences

### Positive

- Old contract files keep loading as the schema evolves.
- A downgrade or mixed-version deployment fails at read time with a clear error
  instead of producing a contract that quietly dropped fields.
- The version is visible in `contract.to_dict()` and reviewable in diffs.

### Negative

- Every future shape change needs a migration entry and a test.
- Contract version and artifact compatibility are two upgrade axes; a deployment
  that rolls back must account for both.

### Neutral

- No change to how contracts are used at runtime, and no new dependency.
- Contracts written before versioning are migrated as version `0`.

## Verification

- `test_contract_version_is_serialized_and_migrated` writes a versionless
  payload, reads it back, and asserts it is upgraded to `CONTRACT_VERSION`.
- `test_newer_contract_version_is_refused` asserts a future version raises
  `ContractVersionError` with category `contract_version`.
