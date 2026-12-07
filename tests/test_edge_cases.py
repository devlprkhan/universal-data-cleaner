"""Edge cases: duplicate labels, unusual dtypes, timezones, and DST."""

from __future__ import annotations

import datetime as dt
import unittest
from typing import Any

import numpy as np
import pandas as pd

from data_cleaner import (
    CleanerConfig,
    DataCleaner,
    content_fingerprint,
    fingerprint_dataframe,
)


def _cleaner(**config: Any) -> DataCleaner:
    return DataCleaner(CleanerConfig(verbose=False, **config))


class DuplicateLabelTests(unittest.TestCase):
    def test_duplicate_columns_are_rejected_everywhere(self) -> None:
        frame = pd.DataFrame([[1, 2]], columns=["a", "a"])
        with self.assertRaises(ValueError):
            _cleaner().fit(frame)
        with self.assertRaises(ValueError):
            _cleaner().transform(frame)
        with self.assertRaises(ValueError):
            content_fingerprint(frame)
        with self.assertRaises(ValueError):
            fingerprint_dataframe(frame)

    def test_duplicate_index_labels_are_preserved(self) -> None:
        frame = pd.DataFrame(
            {
                "amount": [1.0, None, 3.0, 4.0],
                "plan": ["free", "pro", None, "pro"],
            },
            index=[0, 0, 1, 1],
        )
        cleaner = _cleaner().fit(frame)
        cleaned = cleaner.transform(frame)
        self.assertEqual(list(cleaned.index), [0, 0, 1, 1])
        self.assertEqual(len(cleaned), len(frame))

    def test_duplicate_rows_are_not_silently_deduplicated(self) -> None:
        frame = pd.DataFrame({"a": [1, 1, 2], "b": ["x", "x", "y"]})
        cleaned = _cleaner().fit(frame).transform(frame)
        self.assertEqual(len(cleaned), 3)

    def test_multiindex_columns_are_rejected_cleanly(self) -> None:
        columns = pd.MultiIndex.from_tuples([("a", "x"), ("b", "y")])
        frame = pd.DataFrame([[1, 2]], columns=columns)
        with self.assertRaisesRegex(TypeError, "string column names"):
            _cleaner().fit(frame)


class UnusualDtypeTests(unittest.TestCase):
    def test_nullable_dtypes_are_cleaned(self) -> None:
        frame = pd.DataFrame(
            {
                "count": pd.array([1, None, 3, 4], dtype="Int64"),
                "ratio": pd.array([1.5, None, 2.5, 3.5], dtype="Float64"),
                "active": pd.array([True, None, False, True], dtype="boolean"),
                "label": pd.array(["a", None, "b", "a"], dtype="string"),
            }
        )
        cleaner = _cleaner(
            numeric_columns=("count", "ratio"),
            categorical_columns=("active", "label"),
        ).fit(frame)
        cleaned = cleaner.transform(frame)

        self.assertEqual(len(cleaned), 4)
        self.assertFalse(cleaned["count"].isna().any())
        self.assertFalse(cleaned["ratio"].isna().any())
        self.assertFalse(cleaned["label"].isna().any())

    def test_ordered_and_unordered_categories_are_handled(self) -> None:
        frame = pd.DataFrame(
            {
                "ordered": pd.Categorical(
                    ["low", "high", "medium"],
                    categories=["low", "medium", "high"],
                    ordered=True,
                ),
                "plain": pd.Categorical(["a", "b", "a"]),
            }
        )
        cleaned = _cleaner().fit(frame).transform(frame)
        self.assertEqual(list(cleaned["ordered"]), ["low", "high", "medium"])
        self.assertEqual(list(cleaned["plain"]), ["a", "b", "a"])

    def test_mixed_object_column_is_treated_as_categorical(self) -> None:
        frame = pd.DataFrame(
            {"mixed": [1, "two", None, 3.5, True]},
            dtype=object,
        )
        cleaned = _cleaner().fit(frame).transform(frame)
        self.assertEqual(len(cleaned), 5)
        self.assertFalse(cleaned["mixed"].isna().any())

    def test_timedelta_column_is_preserved_as_values(self) -> None:
        frame = pd.DataFrame({"elapsed": pd.to_timedelta([1, 2, 3], unit="D")})
        cleaned = _cleaner().fit(frame).transform(frame)
        self.assertEqual(len(cleaned), 3)
        self.assertEqual(list(cleaned["elapsed"]), list(frame["elapsed"]))

    def test_uint64_above_float_precision_is_preserved(self) -> None:
        values = np.array([2**53 + 1, 2**53 + 3, 2**53 + 5], dtype="uint64")
        frame = pd.DataFrame({"big": values})
        cleaned = _cleaner(preserve_integer_dtypes=True).fit(frame).transform(frame)
        self.assertEqual(list(cleaned["big"]), list(values))

    def test_uint64_beyond_int64_obeys_the_precision_policy(self) -> None:
        values = np.array([2**63, 2**63 + 1, 2**63 + 2], dtype="uint64")
        frame = pd.DataFrame({"big": values})

        with self.assertRaises(ValueError):
            _cleaner(on_precision_loss="raise").fit(frame)

        with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
            cleaned = _cleaner(on_precision_loss="warn").fit(frame).transform(frame)
        self.assertTrue(any("precision" in line.lower() for line in logs.output))
        self.assertEqual(len(cleaned), 3)

    def test_all_missing_datetime_column_fits_and_transforms(self) -> None:
        frame = pd.DataFrame(
            {
                "when": pd.Series([pd.NaT, pd.NaT, pd.NaT], dtype="datetime64[ns]"),
                "value": [1.0, 2.0, 3.0],
            }
        )
        cleaner = _cleaner(datetime_columns=("when",)).fit(frame)
        cleaned = cleaner.transform(frame)
        self.assertEqual(len(cleaned), 3)

    def test_unicode_and_padded_column_names_are_supported(self) -> None:
        frame = pd.DataFrame(
            {
                " leading": [1.0, 2.0],
                "trailing ": [3.0, 4.0],
                "naïve": ["x", "y"],
            }
        )
        cleaned = _cleaner().fit(frame).transform(frame)
        self.assertEqual(len(cleaned), 2)
        self.assertIn(" leading", cleaned.columns)


class TimezoneTests(unittest.TestCase):
    def test_utc_and_new_york_instants_fingerprint_equal(self) -> None:
        utc = pd.DataFrame(
            {
                "when": pd.to_datetime(
                    ["2024-03-10 06:59:00", "2024-03-10 07:00:00"], utc=True
                )
            }
        )
        new_york = utc.copy()
        new_york["when"] = new_york["when"].dt.tz_convert("America/New_York")
        self.assertEqual(content_fingerprint(utc), content_fingerprint(new_york))

    def test_naive_and_aware_datetimes_fingerprint_differently(self) -> None:
        naive = pd.DataFrame({"when": pd.to_datetime(["2024-01-01 12:00:00"])})
        aware = pd.DataFrame(
            {"when": pd.to_datetime(["2024-01-01 12:00:00"], utc=True)}
        )
        self.assertNotEqual(content_fingerprint(naive), content_fingerprint(aware))

    def test_timezone_aware_datetime_column_is_cleaned(self) -> None:
        frame = pd.DataFrame(
            {
                "when": pd.to_datetime(
                    ["2024-03-09 12:00", "2024-03-10 12:00", "2024-03-11 12:00"]
                ).tz_localize("America/New_York"),
                "amount": [1.0, 2.0, 3.0],
            }
        )
        cleaner = _cleaner(
            datetime_columns=("when",),
            datetime_features=("year", "month", "day", "hour", "is_weekend"),
            drop_constant_columns=False,
        ).fit(frame)
        cleaned = cleaner.transform(frame)

        self.assertEqual(list(cleaned["when__year"]), [2024.0, 2024.0, 2024.0])
        self.assertEqual(list(cleaned["when__month"]), [3.0, 3.0, 3.0])
        self.assertEqual(list(cleaned["when__day"]), [9.0, 10.0, 11.0])
        self.assertEqual(list(cleaned["when__hour"]), [12.0, 12.0, 12.0])

    def test_dst_spring_forward_and_fall_back_preserve_wall_clock(self) -> None:
        spring = pd.date_range(
            "2024-03-10 00:00", periods=6, freq="h", tz="America/New_York"
        )
        fall = pd.date_range(
            "2024-11-03 00:00", periods=6, freq="h", tz="America/New_York"
        )
        frame = pd.DataFrame(
            {
                "when": spring.append(fall),
                "amount": np.arange(len(spring) * 2, dtype=float),
            }
        )
        cleaner = _cleaner(
            datetime_columns=("when",),
            datetime_features=("year", "month", "day", "hour"),
        ).fit(frame)
        cleaned = cleaner.transform(frame)

        self.assertEqual(len(cleaned), len(frame))
        # Every hour in a DST transition still parses to a distinct instant,
        # so the generated hour feature follows local wall-clock time.
        self.assertEqual(
            list(cleaned["when__hour"]),
            [float(value.hour) for value in spring]
            + [float(value.hour) for value in fall],
        )

    def test_dst_ambiguous_local_time_is_parsed_deterministically(self) -> None:
        frame = pd.DataFrame({"when": ["2024-11-03 01:30:00", "2024-11-03 01:30:00"]})
        cleaner = _cleaner(datetime_columns=("when",)).fit(frame)
        first = cleaner.transform(frame)
        second = cleaner.transform(frame)
        pd.testing.assert_frame_equal(first, second)

    def test_mixed_timezone_offsets_are_handled(self) -> None:
        frame = pd.DataFrame(
            {"when": ["2024-01-01T00:00:00+00:00", "2024-01-01T00:00:00+05:00"]}
        )
        cleaner = _cleaner(datetime_columns=("when",)).fit(frame)
        cleaned = cleaner.transform(frame)
        self.assertEqual(len(cleaned), 2)

    def test_date_objects_in_an_object_column(self) -> None:
        frame = pd.DataFrame({"when": [dt.date(2024, 1, 1), dt.date(2024, 1, 2), None]})
        cleaner = _cleaner(datetime_columns=("when",)).fit(frame)
        cleaned = cleaner.transform(frame)
        self.assertEqual(list(cleaned["when__day"])[:2], [1.0, 2.0])
        self.assertTrue(np.isfinite(cleaned["when__day"]).all())


class EmptyAndDegenerateTests(unittest.TestCase):
    def test_transform_of_an_empty_batch_preserves_zero_rows(self) -> None:
        train = pd.DataFrame({"a": [1.0, 2.0], "b": ["x", "y"]})
        cleaner = _cleaner().fit(train)
        empty = train.iloc[:0]
        cleaned = cleaner.transform(empty)
        self.assertEqual(len(cleaned), 0)

    def test_single_row_fit_and_transform(self) -> None:
        frame = pd.DataFrame({"a": [1.0], "b": ["x"]})
        cleaned = _cleaner().fit(frame).transform(frame)
        self.assertEqual(len(cleaned), 1)

    def test_constant_and_all_missing_columns(self) -> None:
        frame = pd.DataFrame(
            {
                "constant": ["same", "same", "same"],
                "empty": [None, None, None],
                "value": [1.0, 2.0, 3.0],
            }
        )
        cleaned = _cleaner(drop_constant_columns=True).fit(frame).transform(frame)
        self.assertNotIn("constant", cleaned.columns)
        self.assertEqual(len(cleaned), 3)


if __name__ == "__main__":
    unittest.main()
