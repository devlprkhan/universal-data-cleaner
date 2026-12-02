---
title: "ADR 0005: Artifact manifest integrity verification"
description: "Saving digests the manifest into the artifact so loading can detect metadata edited after save, while keeping pre-digest artifacts loadable with a warning."
---

- **Status:** Accepted
- **Date:** 2026-12-02
- **Deciders:** Maintainers
- **Supersedes:** None
- **Related:** [Artifacts](/artifacts/), [Production guide](/production/), [ADR 0002](/adr/0002-exact-content-fingerprints/)

## Context

A saved cleaner embeds a manifest that records the config, contract, environment
versions, decision log, and optional training fingerprint. `load()` already
checked the artifact format and library major version, but nothing checked
whether the manifest bytes still matched what `save()` wrote. A truncated copy,
a storage tool that rewrote JSON fields, or a deliberate edit could change the
metadata that compatibility checks and audits rely on.

The artifact is a `joblib` pickle, so this cannot be a security boundary against
an attacker who can rewrite the pickle. It can still catch accidental and
casual modification, and it makes tampering with metadata detectable.

## Decision

1. **`save()` embeds an `integrity` block in the manifest**: `algorithm`
   (`sha256`), `scope` (`manifest`), and `digest`.
2. **The digest covers the manifest minus the `integrity` block itself**, over
   canonical JSON: sorted keys, compact separators, and a fixed JSON encoding.
   This makes the digest independent of dict insertion order and of the joblib
   compression level.
3. **`load(verify_integrity=True)` — the default — raises
   `ArtifactIntegrityError` on a mismatch.** The exception category is
   `artifact_integrity`.
4. **Artifacts without an integrity block still load** with an
   `artifact.integrity_missing` warning, so upgrading the library does not
   strand artifacts written by earlier releases.
5. **`verify_integrity=False` skips the check**, for a knowingly modified
   artifact.
6. **The block is not a signature.** Documentation states the trust boundary:
   treat artifacts as code and keep them in a controlled location.

## Consequences

### Positive

- Accidental or deliberate edits to embedded metadata are detected at load time.
- The check needs no network access, no key management, and no new dependency.
- Older artifacts remain usable; the upgrade path is a warning, not a break.

### Negative

- The manifest now has one more field, and tools that compare manifests
  byte-for-byte must ignore `integrity` or recompute it.
- A user who edits the manifest to fix a path must also pass
  `verify_integrity=False`.
- It is explicitly not protection against a malicious artifact author.

### Neutral

- Artifact format version stays `2`; the block is additive within it.
- `artifact_manifest()` returns the integrity block like any other field.

## Verification

- `test_saved_artifact_embeds_and_verifies_integrity` checks the algorithm and
  scope, and that a round trip preserves the digest.
- `test_tampered_manifest_is_refused` edits a manifest field, asserts
  `ArtifactIntegrityError` with category `artifact_integrity`, and confirms
  `verify_integrity=False` still loads.
- `test_artifact_without_integrity_warns` removes the block and asserts a warning
  while loading succeeds.
