"""scikit-learn compatibility contract.

``DataCleaner`` deliberately requires a pandas ``DataFrame`` as input, so the
full ``sklearn.utils.estimator_checks.check_estimator`` suite does not apply
unchanged: most checks feed NumPy arrays, sparse matrices, or 1-D input. The
checks that are relevant to a tabular transformer are exercised here, and the
deliberate differences are documented in ``docs/content/sklearn-compatibility.md``.
"""

from __future__ import annotations

import pickle
import unittest

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.exceptions import NotFittedError
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.utils.validation import check_is_fitted

from data_cleaner import CleanerConfig, DataCleaner


def _frame(rows: int = 20) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    return pd.DataFrame(
        {
            "amount": rng.normal(50, 10, rows),
            "quantity": rng.integers(1, 10, rows),
            "plan": rng.choice(["free", "pro"], rows),
        }
    )


class EstimatorContractTests(unittest.TestCase):
    def test_clone_preserves_configuration_and_is_unfitted(self) -> None:
        config = CleanerConfig(cap_outliers=True, verbose=False)
        cleaner = DataCleaner(config).fit(_frame())
        cloned = clone(cleaner)

        self.assertIsInstance(cloned, DataCleaner)
        self.assertEqual(cloned.config, config)
        self.assertFalse(hasattr(cloned, "n_features_in_"))

    def test_get_params_and_set_params_round_trip(self) -> None:
        config = CleanerConfig(verbose=False)
        cleaner = DataCleaner(config)
        self.assertIs(cleaner.get_params()["config"], config)

        replacement = CleanerConfig(cap_outliers=True, verbose=False)
        returned = cleaner.set_params(config=replacement)
        self.assertIs(returned, cleaner)
        self.assertIs(cleaner.config, replacement)

    def test_fit_returns_self_and_sets_sklearn_attributes(self) -> None:
        frame = _frame()
        cleaner = DataCleaner(CleanerConfig(verbose=False))
        returned = cleaner.fit(frame)

        self.assertIs(returned, cleaner)
        self.assertEqual(cleaner.n_features_in_, len(frame.columns))
        self.assertEqual(list(cleaner.feature_names_in_), list(frame.columns))
        self.assertEqual(
            list(cleaner.get_feature_names_out()),
            list(cleaner.transform(frame).columns),
        )

    def test_unfitted_estimator_raises_not_fitted_error(self) -> None:
        cleaner = DataCleaner(CleanerConfig(verbose=False))
        with self.assertRaises(NotFittedError):
            check_is_fitted(cleaner)
        with self.assertRaises(Exception) as context:
            cleaner.transform(_frame())
        self.assertIsInstance(context.exception, (NotFittedError, ValueError))

    def test_fit_transform_matches_fit_then_transform(self) -> None:
        frame = _frame()
        combined = DataCleaner(CleanerConfig(verbose=False)).fit_transform(frame)
        separate = DataCleaner(CleanerConfig(verbose=False)).fit(frame).transform(frame)
        pd.testing.assert_frame_equal(combined, separate)

    def test_transform_is_subset_invariant(self) -> None:
        frame = _frame()
        cleaner = DataCleaner(CleanerConfig(verbose=False)).fit(frame)
        full = cleaner.transform(frame)
        subset = cleaner.transform(frame.iloc[:5])
        pd.testing.assert_frame_equal(subset, full.iloc[:5])

    def test_fit_does_not_mutate_constructor_parameters(self) -> None:
        config = CleanerConfig(verbose=False)
        cleaner = DataCleaner(config)
        before = cleaner.get_params()
        cleaner.fit(_frame())
        self.assertEqual(cleaner.get_params(), before)
        self.assertIs(cleaner.get_params()["config"], config)

    def test_fitted_estimator_pickles_without_artifact_metadata(self) -> None:
        frame = _frame()
        cleaner = DataCleaner(CleanerConfig(verbose=False)).fit(frame)
        restored = pickle.loads(pickle.dumps(cleaner))
        pd.testing.assert_frame_equal(
            cleaner.transform(frame), restored.transform(frame)
        )

    def test_pipeline_integration(self) -> None:
        frame = _frame()[["amount", "quantity"]]
        pipeline = Pipeline(
            [
                ("clean", DataCleaner(CleanerConfig(verbose=False))),
                ("model", Ridge()),
            ]
        )
        target = frame["amount"].to_numpy()
        pipeline.fit(frame, target)
        predictions = pipeline.predict(frame)
        self.assertEqual(predictions.shape, (len(frame),))
        self.assertTrue(np.isfinite(predictions).all())

    def test_repr_is_informative(self) -> None:
        text = repr(DataCleaner(CleanerConfig(verbose=False)))
        self.assertIn("DataCleaner", text)
        self.assertIn("CleanerConfig", text)

    def test_feature_names_out_after_fit(self) -> None:
        frame = _frame()
        cleaner = DataCleaner(CleanerConfig(verbose=False)).fit(frame)
        names = cleaner.get_feature_names_out()
        self.assertTrue(all(isinstance(name, str) for name in names))
        self.assertEqual(len(names), len(cleaner.transform(frame).columns))


if __name__ == "__main__":
    unittest.main()
