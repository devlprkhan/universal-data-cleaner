"""Property-based and fuzz tests for adversarial and malformed input.

These tests assert invariants that must hold for *every* input, not just the
hand-written examples in the rest of the suite. Hypothesis shrinks any failure
to a minimal counterexample, which makes regressions reproducible.
"""

from __future__ import annotations

import io
import json
import math
import unittest
from typing import Any

import numpy as np
import pandas as pd
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from data_cleaner import (
    CleanerConfig,
    ColumnSpec,
    DataCleaner,
    DataContract,
    content_fingerprint,
    fingerprint_dataframe,
    read_csv_safe,
)

# Keep the suite fast enough for every CI leg while still exploring broadly.
PROPERTY_SETTINGS = settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


def _scalar(dtype: str) -> st.SearchStrategy[Any]:
    """Build a scalar strategy that fits a supported pandas dtype."""
    if dtype == "int64":
        return st.integers(min_value=-(2**31), max_value=2**31 - 1)
    if dtype == "float64":
        return st.one_of(
            st.floats(allow_nan=True, allow_infinity=True),
            st.integers(min_value=-(10**9), max_value=10**9).map(float),
        )
    if dtype == "bool":
        return st.booleans()
    if dtype == "string":
        return st.text(max_size=12)
    if dtype == "category":
        return st.sampled_from(["a", "b", "c", "d"])
    raise AssertionError(dtype)


@st.composite
def frames(draw: st.DrawFn) -> pd.DataFrame:
    """Generate a small frame with unique column names and mixed dtypes."""
    n_columns = draw(st.integers(min_value=1, max_value=4))
    n_rows = draw(st.integers(min_value=1, max_value=15))
    names = [f"col_{index}" for index in range(n_columns)]
    columns: dict[str, pd.Series] = {}
    for name in names:
        dtype = draw(
            st.sampled_from(["int64", "float64", "bool", "string", "category"])
        )
        values = [draw(_scalar(dtype)) for _ in range(n_rows)]
        series = pd.Series(values, name=name)
        if dtype == "int64":
            series = series.astype("int64")
        elif dtype == "float64":
            series = series.astype("float64")
        elif dtype == "bool":
            series = series.astype("bool")
        elif dtype == "string":
            series = series.astype("object")
        else:
            series = series.astype("category")
        # Sprinkle missing values through every dtype, including nullable ones.
        if draw(st.booleans()):
            series = series.mask(
                [draw(st.booleans()) for _ in range(n_rows)], other=pd.NA
            )
        columns[name] = series
    return pd.DataFrame(columns)


def _config_for(frame: pd.DataFrame) -> CleanerConfig:
    """Declare numeric/categorical roles so generated frames fit predictably."""
    numeric = [
        name
        for name in frame.columns
        if pd.api.types.is_numeric_dtype(frame[name].dtype)
        and not pd.api.types.is_bool_dtype(frame[name].dtype)
    ]
    categorical = [name for name in frame.columns if name not in numeric]
    return CleanerConfig(
        numeric_columns=tuple(numeric),
        categorical_columns=tuple(categorical),
        verbose=False,
    )


class PropertyBasedTransformTests(unittest.TestCase):
    @PROPERTY_SETTINGS
    @given(frame=frames())
    def test_fit_transform_never_mutates_input_and_preserves_rows(
        self, frame: pd.DataFrame
    ) -> None:
        original = frame.copy(deep=True)
        cleaner = DataCleaner(_config_for(frame)).fit(frame)
        cleaned = cleaner.transform(frame)

        pd.testing.assert_frame_equal(frame, original)
        self.assertEqual(len(cleaned), len(original))
        self.assertFalse(cleaned.columns.has_duplicates)

    @PROPERTY_SETTINGS
    @given(frame=frames())
    def test_transform_is_deterministic(self, frame: pd.DataFrame) -> None:
        cleaner = DataCleaner(_config_for(frame)).fit(frame)
        first = cleaner.transform(frame)
        second = cleaner.transform(frame)
        pd.testing.assert_frame_equal(first, second)

    @PROPERTY_SETTINGS
    @given(frame=frames())
    def test_transform_does_not_mutate_learned_state(self, frame: pd.DataFrame) -> None:
        cleaner = DataCleaner(_config_for(frame)).fit(frame)
        before = {
            key: value
            for key, value in vars(cleaner).items()
            if key not in {"decisions_", "drift_report_"}
        }
        first = cleaner.transform(frame)
        cleaner.transform(frame.sample(frac=1.0, random_state=0))
        second = cleaner.transform(frame)
        after = {
            key: value
            for key, value in vars(cleaner).items()
            if key not in {"decisions_", "drift_report_"}
        }
        self.assertEqual(set(before), set(after))
        pd.testing.assert_frame_equal(first, second)


class ContentFingerprintPropertyTests(unittest.TestCase):
    @PROPERTY_SETTINGS
    @given(frame=frames())
    def test_fingerprint_is_stable_and_detects_value_changes(
        self, frame: pd.DataFrame
    ) -> None:
        baseline = content_fingerprint(frame)
        self.assertEqual(baseline, content_fingerprint(frame.copy(deep=True)))
        self.assertEqual(baseline, content_fingerprint(frame, list(frame.columns)))

        mutated = frame.copy(deep=True)
        column = mutated.columns[0]
        series = mutated[column]
        original = series.iloc[0]
        replacement: Any
        if isinstance(series.dtype, pd.CategoricalDtype):
            alternatives = [
                value for value in series.cat.categories if value != original
            ]
            replacement = alternatives[0] if alternatives else pd.NA
        elif isinstance(original, (bool, np.bool_)):
            replacement = not bool(original)
        elif isinstance(original, (int, np.integer, float, np.floating)):
            replacement = 123456789
        else:
            replacement = "definitely-different-value"
        mutated.at[mutated.index[0], column] = replacement
        if content_fingerprint(mutated) == baseline:
            # Only a genuine no-op replacement (for example NaN -> NaN) may
            # collide; the canonical encoding treats every NaN as missing.
            self.assertTrue(pd.isna(original) and pd.isna(replacement))

    @PROPERTY_SETTINGS
    @given(frame=frames())
    def test_fingerprint_distinguishes_column_and_row_order(
        self, frame: pd.DataFrame
    ) -> None:
        baseline = content_fingerprint(frame)
        if len(frame.columns) > 1:
            reordered = frame[list(reversed(frame.columns))]
            self.assertNotEqual(baseline, content_fingerprint(reordered))
        if len(frame) > 1:
            shuffled = frame.iloc[::-1]
            if not shuffled.reset_index(drop=True).equals(frame.reset_index(drop=True)):
                self.assertNotEqual(baseline, content_fingerprint(shuffled))
        if len(frame) > 1 and len(frame.columns) > 1:
            self.assertEqual(baseline, content_fingerprint(frame, list(frame.columns)))

    @PROPERTY_SETTINGS
    @given(frame=frames())
    def test_summary_fingerprint_is_deterministic(self, frame: pd.DataFrame) -> None:
        self.assertEqual(fingerprint_dataframe(frame), fingerprint_dataframe(frame))


class ContractRoundTripPropertyTests(unittest.TestCase):
    @PROPERTY_SETTINGS
    @given(
        name=st.text(
            alphabet=st.characters(blacklist_categories=("Cs",)),  # type: ignore[arg-type]
            min_size=1,
            max_size=20,
        ),
        required=st.booleans(),
        dtype=st.sampled_from(
            ["string", "Int64", "float64", "boolean", "datetime64[ns]"]
        ),
        nullable=st.booleans(),
    )
    def test_contract_json_round_trip(
        self, name: str, required: bool, dtype: str, nullable: bool
    ) -> None:
        contract = DataContract(
            columns=(
                ColumnSpec(
                    name=name, dtype=dtype, required=required, nullable=nullable
                ),
            )
        )
        restored = DataContract.from_json(contract.to_json())
        self.assertEqual(restored.to_dict(), contract.to_dict())
        self.assertEqual(json.loads(restored.to_json()), json.loads(contract.to_json()))


class CsvFuzzTests(unittest.TestCase):
    @PROPERTY_SETTINGS
    @given(
        text=st.text(
            alphabet=st.characters(
                blacklist_categories=("Cs",),  # type: ignore[arg-type]
                whitelist_characters=",;\t\n\r\"'0123456789abcXYZ .-_%$()",
            ),
            max_size=200,
        )
    )
    def test_read_csv_safe_either_returns_a_frame_or_a_documented_error(
        self, text: str
    ) -> None:
        """Arbitrary CSV-ish text must not crash with an unexpected exception."""
        try:
            frame, report = read_csv_safe(io.StringIO(text), on_error="ignore")
        except (ValueError, TypeError, UnicodeError):
            # pandas parser errors subclass ValueError; both are documented
            # user-facing failures for malformed input.
            return
        self.assertIsInstance(frame, pd.DataFrame)
        self.assertIsInstance(report.to_dict(), dict)

    @PROPERTY_SETTINGS
    @given(
        text=st.text(
            alphabet=st.characters(
                blacklist_categories=("Cs",),  # type: ignore[arg-type]
                whitelist_characters="0123456789,.\n\r+-eEabc",
            ),
            max_size=200,
        )
    )
    def test_numeric_parser_never_silently_invents_values(self, text: str) -> None:
        try:
            frame, _ = read_csv_safe(io.StringIO(text), on_error="ignore")
        except (ValueError, TypeError, UnicodeError):
            return
        for column in frame.columns:
            series = frame[column]
            if pd.api.types.is_numeric_dtype(series.dtype):
                self.assertFalse(
                    np.isinf(series.dropna().to_numpy(dtype=float)).any(),
                    "ingestion must not produce infinite numeric values",
                )


class MalformedInputTests(unittest.TestCase):
    def test_duplicate_columns_are_rejected_before_any_work(self) -> None:
        frame = pd.DataFrame([[1, 2]], columns=["a", "a"])
        with self.assertRaises(ValueError):
            DataCleaner().fit(frame)
        with self.assertRaises(ValueError):
            content_fingerprint(frame)
        with self.assertRaises(ValueError):
            fingerprint_dataframe(frame)

    def test_unsupported_complex_dtype_is_rejected_with_type_error(self) -> None:
        frame = pd.DataFrame({"z": np.array([1 + 2j, 3 + 4j])})
        with self.assertRaises(TypeError):
            DataCleaner().fit(frame)

    def test_non_dataframe_inputs_are_rejected(self) -> None:
        with self.assertRaises(TypeError):
            DataCleaner().fit([1, 2, 3])  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            content_fingerprint("not a frame")  # type: ignore[arg-type]

    def test_nan_and_infinity_are_hashed_canonically(self) -> None:
        left = pd.DataFrame({"value": [math.nan, math.inf, -math.inf, 1.0]})
        right = pd.DataFrame({"value": [math.nan, math.inf, -math.inf, 1.0]})
        self.assertEqual(content_fingerprint(left), content_fingerprint(right))
        different = pd.DataFrame({"value": [math.nan, math.inf, math.inf, 1.0]})
        self.assertNotEqual(content_fingerprint(left), content_fingerprint(different))

    def test_non_string_column_names_are_supported_by_fingerprints(self) -> None:
        frame = pd.DataFrame({0: [1, 2], 1: ["a", "b"]})
        self.assertEqual(content_fingerprint(frame), content_fingerprint(frame.copy()))
        self.assertEqual(
            fingerprint_dataframe(frame), fingerprint_dataframe(frame.copy())
        )

    def test_non_string_column_names_are_rejected_by_the_cleaner(self) -> None:
        frame = pd.DataFrame({0: [1, 2], 1: ["a", "b"]})
        with self.assertRaisesRegex(TypeError, "string column names"):
            DataCleaner(CleanerConfig(verbose=False)).fit(frame)


if __name__ == "__main__":
    unittest.main()
