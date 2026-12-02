---
title: "Contracts & drift"
description: "contract = DataContract, ColumnSpec, ColumnSpec), ColumnSpec, ColumnSpec, ColumnSpec, , strict=True, )"
---

<p class="lead">A contract makes the assumptions about your data explicit. The cleaner can then check those assumptions on every transform and report drift instead of silently producing a different schema.</p>

## A small contract

```python
from data_cleaner import CleanerConfig, ColumnSpec, DataCleaner, DataContract

contract = DataContract(
    columns=[
        ColumnSpec("customer_id", role="id"),
        ColumnSpec("age", role="numeric", min_value=0, max_value=120),
        ColumnSpec("plan", role="category", allowed_values=("free", "pro", "team")),
        ColumnSpec("email", role="text", pattern=r"[^@]+@[^@]+\.[^@]+"),
        ColumnSpec("notes", role="ignore"),
        ColumnSpec("coupon", role="category", required=False),
    ],
    strict=True,
)

cleaner = DataCleaner(CleanerConfig(contract=contract, on_drift="warn"))
cleaner.fit(X_train)

X_test_clean = cleaner.transform(X_test)
print(cleaner.drift_report())
```

The input frame is still cleaned. Drift is **reported**, not repaired.

## Required and optional columns

Every declared column is required by default. When you pass an explicit contract
to :class:`DataCleaner`, `fit()` checks the training frame before learning
anything and raises `ValueError` if a required column is missing:

```text
Training data is missing required contract columns: ['customer_id'].
Add them to the training frame or set required=False on the column spec.
```

This catches a broken training schema immediately instead of surfacing it later
as a drift warning. Two cases are always allowed to be absent:

- `ColumnSpec(..., required=False)` marks an optional column.
- `ColumnSpec(..., role="ignore")` marks a column the cleaner drops anyway.

An inferred contract never needs this check because it is built from the columns
that are present. Optional columns that *are* present during `fit()` become part
of the learned schema and are required at `transform()` time, like any other
learned column.

## Column roles

| Role | Meaning |
| --- | --- |
| `numeric` | A measurement; numeric coercion, imputation, and outlier capping |
| `category` | A categorical value; mode/constant imputation and unseen policy |
| `boolean` | A boolean value; boolean coercion and imputation |
| `datetime` | A timestamp; parsed and expanded into calendar features |
| `id` | An identifier; treated as text, never numeric-imputed or capped |
| `text` | Free text; treated as categorical text and protected from unseen replacement |
| `ignore` | Dropped from the output and skipped by contract checks |

`None` means “infer from the dtype.” Roles accept common aliases such as
`measure`, `categorical`, `string`, `bool`, `date`, `identifier`, and `drop`.

## `ColumnSpec` reference

| Field | Default | Purpose |
| --- | --- | --- |
| `name` | required | Column name |
| `role` | `None` | Semantic role from the table above |
| `dtype` | `None` | Broad kind or exact dtype to expect |
| `required` | `True` | Whether the column must be present in the training frame |
| `nullable` | `True` | Whether missing values are allowed |
| `unique` | `False` | Whether non-null values must be unique |
| `allowed_values` | `None` | Allowed category values |
| `min_value` | `None` | Inclusive lower bound for numeric values |
| `max_value` | `None` | Inclusive upper bound for numeric values |
| `pattern` | `None` | Full-match regular expression for string values |
| `date_format` | `None` | Optional date format hint |
| `preserve_leading_zeros` | `False` | Keep identifier values as strings |
| `severity` | `"error"` | Severity of this spec's contract findings |

## Drift checks

| Check | Severity | Trigger |
| --- | --- | --- |
| `missing_column` | spec severity | A required declared column is absent |
| `unexpected_column` | warning | `strict=True` and the frame has an undeclared column |
| `dtype_change` | spec severity | The column's broad kind changed |
| `unexpected_missing` | spec severity | A non-nullable column has missing values |
| `unexpected_category` | spec severity | A value falls outside `allowed_values` |
| `value_out_of_range` | spec severity | A numeric value falls outside the declared bounds |
| `pattern_mismatch` | spec severity | A string does not fully match `pattern` |
| `duplicate_values` | spec severity | `unique=True` and duplicate non-null values exist |

Identifier and text columns are allowed to arrive as either numeric-looking or
object dtype; that is not reported as `dtype_change`.

An inferred contract records the kind each column actually arrived with at fit
time, not the role-derived kind. A column declared through `datetime_columns`
that is supplied as date-like text therefore validates without a `dtype_change`
finding, while the cleaner still parses it and expands calendar features. Set
`dtype` explicitly on a hand-written `ColumnSpec` to pin the expected input kind.

## Drift policy

```python
CleanerConfig(on_drift="warn")
```

| Value | Behavior |
| --- | --- |
| `"warn"` | Log the report and continue (default) |
| `"raise"` | Raise `ValueError` when any error-severity finding exists |
| `"ignore"` | Record findings in `drift_report()` without logging |

Missing fitted input columns are always fatal, regardless of `on_drift`. The
cleaner learned parameters for those columns and cannot safely reconstruct them,
so `transform()` raises instead of silently producing a different feature set.
The drift policy governs other findings such as extra columns, dtype changes,
categories, and ranges.

```python
report = cleaner.drift_report()

if not report.empty:
    print(report[["column", "check", "severity", "message"]])
```

`DriftReport` exposes `findings`, `has_drift`, `errors`, `warnings`, `summary()`,
`to_markdown()`, and `raise_if_invalid()`.

## Infer a contract automatically

If you do not pass a contract and `infer_contract=True` (the default), the
cleaner infers a conservative contract from the training schema:

```python
cleaner = DataCleaner()
cleaner.fit(X_train)

contract = cleaner.fitted_contract()
```

You can also infer one explicitly:

```python
contract = DataContract.from_frame(X_train, strict=True)
```

Inference captures column names, broad kinds, and nullability. Add explicit
specs when you need allowed values, ranges, patterns, or uniqueness checks.

## Validate a batch directly

`DataContract.validate()` returns the same report type used by the expectations
API:

```python
result = contract.validate(X_new)

result.success
result.failures
result.to_markdown()
result.raise_if_failed()
```

Use `contract.check(X_new)` when you specifically want the `DriftReport` with
its `expected` / `actual` columns.

## Serialize the contract

Contracts are JSON-serializable and can be versioned with the model:

```python
payload = contract.to_json()
restored = DataContract.from_json(payload)
```

YAML support is optional and requires `pyyaml`:

```bash
pip install pyyaml
```

```python
contract.to_yaml()
DataContract.from_yaml(payload)
```

Store the contract next to the fitted cleaner so training and serving agree on
roles, bounds, and allowed values.

### Contract versions and migrations

Every serialized contract carries an explicit `version` field. The current
version is exported as `CONTRACT_VERSION`:

```python
from data_cleaner import CONTRACT_VERSION

payload = contract.to_json()
payload  # includes '"version": 1'
```

`DataContract.from_json()` and `from_dict()` accept older payloads, migrate them
in memory, and raise `ContractVersionError` when a file was written by a newer
release than the one reading it:

```python
from data_cleaner import ContractVersionError

try:
    contract = DataContract.from_json(payload)
except ContractVersionError as exc:
    logger.error("contract rejected: %s", exc)
```

A contract version, an artifact format version, and the package version are
three different things. The contract version changes only when the stored JSON
shape changes, not when a cleaner learns new values. Use
`DataCleaner.save()`/`load()` for the fitted state; the JSON payload remains a
reviewable, diff-friendly companion.

## Production tips

- Set `on_drift="raise"` when an unexpected schema change should stop the job.
- Use `role="id"` for identifiers so they are never treated as measurements.
- Use `role="ignore"` for operational columns you do not want in the output.
- Keep `strict=False` if upstream systems may add harmless columns; otherwise
  `strict=True` surfaces them as warnings.
- Prefer explicit specs for anything a model depends on: ranges, categories,
  regexes, and uniqueness.
