---
title: "scikit-learn compatibility"
description: "How DataCleaner fits scikit-learn pipelines, which estimator conventions it follows, and the deliberate differences from check_estimator."
---

`DataCleaner` subclasses `sklearn.base.TransformerMixin` and
`sklearn.base.BaseEstimator`, so it works inside `Pipeline`, `ColumnTransformer`,
`clone`, `GridSearchCV`, and `cross_val_score` like any other transformer. It is
a transformer, not a predictor: it has no `predict` method.

## What is guaranteed

The compatibility contract is covered by `tests/test_sklearn_compat.py` on every
supported Python version and on Linux, macOS, and Windows:

- `clone(cleaner)` returns an unfitted estimator with the same `config`.
- `get_params()` and `set_params()` round-trip the constructor argument.
- `fit(X)` returns `self` and sets `n_features_in_`, `feature_names_in_`, and
  `get_feature_names_out()`.
- Calling `transform` before `fit` raises `NotFittedError` (or a documented
  `ValueError`).
- `fit_transform(X)` equals `fit(X).transform(X)`.
- Transforming a subset equals the matching rows of transforming the full frame.
- A fitted cleaner pickles and restores without artifact metadata.
- `Pipeline([("clean", DataCleaner(...)), ("model", Ridge())])` trains and
  predicts on numeric output.
- `fit` does not mutate the constructor parameters.

## Deliberate differences from `check_estimator`

The full `sklearn.utils.estimator_checks.check_estimator` suite is not run
unchanged. Most checks feed NumPy arrays, sparse matrices, or 1-D input, and this
estimator intentionally requires a labelled pandas `DataFrame`:

| Convention | Behavior | Why |
| --- | --- | --- |
| Input type | `fit`/`transform` require a `pandas.DataFrame`; other inputs raise `TypeError`. | Column labels drive role inference, contract matching, and leak-safe drift checks. A bare NumPy array has no stable schema. |
| Column names | Must be strings; integer or tuple labels raise `TypeError`. | Contracts and generated feature names are string-keyed and must round-trip through JSON. |
| Empty training data | `fit` raises `ValueError`; transforming an empty batch returns an empty frame. | There is nothing to learn from zero rows, but an empty inference batch is valid. |
| NaN and infinity | Handled by imputation and coercion according to `CleanerConfig`; not rejected. | Cleaning is the purpose of the estimator. Use `on_precision_loss` and contract rules to enforce stricter policies. |
| `config` parameter | `__init__` stores a resolved `CleanerConfig()` when `None` is passed, so `get_params()["config"]` is a config object. | `DataCleaner().config` is a documented, inspectable attribute; `clone` and `set_params` still work. |
| Sparse input | Rejected with `TypeError`; sparse matrices are not supported. | The cleaning operations are pandas/NumPy dense operations. |
| Output | A pandas `DataFrame` with preserved index, column order, and documented dtypes. | Downstream pandas code expects labels and dtypes, not a bare array. |

If a check in a future scikit-learn release starts failing for a reason not
listed here, treat it as a compatibility bug and add a test rather than widening
this table silently.

## Running the compatibility tests

```bash
uv run pytest tests/test_sklearn_compat.py
```

The minimum supported scikit-learn version is 1.4; CI also tests the latest
release and pandas 2.x/3.x.

## See also

- [Leak-safe workflow](/leak-safe-workflow/)
- [Production guide](/production/)
- [ADR 0007: testing and supply-chain gates](/adr/0007-testing-and-supply-chain-gates/)
