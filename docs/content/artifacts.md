---
title: "Artifacts & reproducibility"
description: "Every learned or configured rule is recorded during fit:"
---

<p class="lead">A fitted cleaner is only useful if the next process can prove it is using the same rules. This page covers the audit trail, manifests, fingerprints, and saved artifacts that make that possible.</p>

## The decision log

Every learned or configured rule is recorded during `fit()`:

```python
log = cleaner.decision_log()
log[log["action"] == "cap_outliers"]
```

The columns are:

| Column | Meaning |
| --- | --- |
| `column` | The source column |
| `action` | What happened, such as `impute` or `cap_outliers` |
| `reason` | Why it happened |
| `source` | `learned`, `config`, `contract`, or `inferred` |
| `before` | The value before the decision, when relevant |
| `after` | The value after the decision, when relevant |

Typical actions include `impute`, `cap_outliers`, `expand_datetime`,
`add_missing_indicator`, `drop_column`, and `unseen_category_policy`.

The log is a tidy DataFrame, so it can be shipped to an experiment tracker or
compared between two model versions.

## The artifact manifest

`to_manifest()` builds a JSON-serializable description of the fitted cleaner:

```python
import json

manifest = cleaner.to_manifest(X_train, include_fingerprint=True)
print(json.dumps(manifest, indent=2))
```

The manifest contains:

- library and artifact versions
- pandas, numpy, and scikit-learn versions
- the cleaner configuration and contract
- the input schema and output columns
- fitted state and the decision log
- an optional training fingerprint
- a digest of the manifest itself, so `load()` can detect later edits
- a UTC timestamp

Use `include_fingerprint=True` when you want lineage without storing the data.
Set `CleanerConfig(fingerprint_on_fit=True)` to compute the training fingerprint
once during `fit()`, so `to_manifest()` needs no data later.

## Save and load

```python
cleaner.save("artifacts/data_cleaner.joblib")

restored = DataCleaner.load("artifacts/data_cleaner.joblib")
X_new_clean = restored.transform(X_new)
```

`save()` embeds the manifest and the training fingerprint in the artifact. It
writes to a temporary file in the destination directory, reads the file back to
validate it, and then atomically replaces the target with `os.replace`. A failed
or interrupted save leaves the previous artifact intact and removes the partial
file. `load()` refuses artifacts written by an incompatible artifact format or
library major version and raises `ArtifactCompatibilityError`. The artifact
format for the 2.x line is `2`.

The manifest also records the pandas, NumPy, and scikit-learn versions used to
write the artifact. If a major version differs at load time, `load()` logs a
warning by default. Promote that warning to an error when a mismatched runtime
must never load the artifact:

```python
restored = DataCleaner.load(
    "artifacts/data_cleaner.joblib",
    strict_environment=True,
)
```

If you have deliberately accepted the risk, load an incompatible artifact with a
warning:

```python
restored = DataCleaner.load(
    "artifacts/data_cleaner.joblib",
    allow_incompatible=True,
)
```

`verify_version=False` skips the compatibility check entirely. Artifacts are
restored with `joblib`, which uses pickle; only load files you trust.

### Manifest integrity

`save()` also stores a digest of the manifest inside the artifact. On load, the
manifest is re-canonicalized and compared; a mismatch means the embedded
metadata was altered after it was written:

```python
from data_cleaner import ArtifactIntegrityError

try:
    restored = DataCleaner.load("artifacts/data_cleaner.joblib")
except ArtifactIntegrityError as exc:
    logger.error("artifact rejected: %s", exc)
```

This detects accidental or deliberate edits to the embedded manifest — config,
contract, environment versions, decision log, and fingerprint. It is not a
signature: an attacker who can rewrite the pickle can also rewrite the digest.
Treat it as an integrity check for storage and transfer, and keep artifacts in
a controlled location.

Artifacts written before integrity digests existed still load. With
`verify_integrity=True` (the default) `load()` logs an `artifact.integrity_missing`
warning instead of failing, so upgrades do not break existing deployments. Pass
`verify_integrity=False` to load a knowingly modified artifact without the
check.

### Why the library still uses joblib

We evaluated `skops.io` for untrusted artifacts. It requires converting every
nested object through a trusted-type allowlist and does not transparently cover
the full pandas and scikit-learn state stored in a cleaner. Adding it as a
runtime dependency would break the library's dependency-light guarantee, so the
2.x line continues to use `joblib` and documents the trust boundary: treat
artifacts as code, store them in a controlled location, and never load a file
from an untrusted source.

Use `artifact_manifest()` on a loaded cleaner to inspect what was stored:

```python
restored.artifact_manifest()
```

## Fingerprints

Two fingerprints answer two different questions.

`fingerprint_dataframe()` hashes the schema plus summary statistics. It never
hashes raw values, so it is safe to log and compare across systems. Use it to
ask *"did the schema or rough distribution drift?"*

`content_fingerprint()` hashes the actual cell values, dtypes, column order, and
row order. Use it to ask *"is this exactly the same batch?"* It canonicalizes
NaN and missing values, hashes integers at full 64-bit width so values above
`2**53` stay distinguishable, and optionally includes the index.

```python
from data_cleaner import (
    assert_content_stable,
    assert_schema_stable,
    compare_fingerprints,
    content_fingerprint,
    fingerprint_dataframe,
)

# Lineage: schema and rough distribution
expected = fingerprint_dataframe(X_train)
assert_schema_stable(X_new, expected)  # raises ValueError on schema/stat drift

# Integrity: exact values, dtypes, and row order
expected_content = content_fingerprint(X_train)
assert_content_stable(X_train_reloaded, expected_content)
```

A content fingerprint is a checksum, not a signature or an anonymization
scheme: a low-entropy frame can be brute-forced from it. Store it beside an
artifact when you need to prove the data did not change; do not publish it for
secret data.

Use fingerprints to:

- verify a batch still has the expected schema and rough distribution
- prove that a reloaded or copied batch is byte-for-byte identical
- detect accidental changes between training and serving
- store a compact lineage marker next to a model

Fingerprints are not a substitute for a contract. They summarize; a
[contract](/contracts/) states what is allowed.

## A practical artifact bundle

A reproducible model artifact usually contains:

```text
artifacts/
├── data_cleaner.joblib    # fitted cleaner + embedded manifest
├── contract.json          # reviewable schema and roles
└── manifest.json          # optional external copy for the model registry
```

```python
cleaner.save("artifacts/data_cleaner.joblib")
contract.to_json()  # write this to artifacts/contract.json
manifest = cleaner.to_manifest(X_train, include_fingerprint=True)
```

## Versioning notes

- The package version is exposed as `data_cleaner.__version__`.
- The artifact format version is separate and remains `2` for the 2.x line.
- Serialized contracts carry their own `version` (`CONTRACT_VERSION`) and migrate
  older payloads on read.
- `load()` checks the artifact version and the embedded manifest digest by
  default.
- A contract or configuration change can change the manifest without changing
  the artifact format.

## Next steps

- [Contracts & drift](/contracts/) for the schema rules referenced by manifests.
- [Batch reporting](/reporting/) for reviewing decisions, drift, and validation together.
- [Production guide](/production/) for how to use these artifacts safely.
- [API reference](/api/) for the exact method signatures.
