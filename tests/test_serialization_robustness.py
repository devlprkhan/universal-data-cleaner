"""Serialization corruption and interrupted-write tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import joblib
import pandas as pd

from data_cleaner import (
    ArtifactIntegrityError,
    CleanerConfig,
    ContractVersionError,
    DataCleaner,
    DataContract,
)


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "amount": [10.0, None, 30.0, 40.0],
            "plan": ["free", "pro", "free", "pro"],
        }
    )


def _fitted() -> DataCleaner:
    return DataCleaner(CleanerConfig(verbose=False)).fit(_frame())


class ArtifactCorruptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.directory = Path(self._directory.name)
        self.path = self.directory / "cleaner.joblib"

    def test_zero_byte_artifact_is_rejected(self) -> None:
        self.path.write_bytes(b"")
        with self.assertRaises(ValueError):
            DataCleaner.load(self.path)

    def test_random_bytes_are_rejected(self) -> None:
        self.path.write_bytes(b"\x00\x01\x02not-an-artifact")
        with self.assertRaises(ValueError):
            DataCleaner.load(self.path)

    def test_truncated_artifact_is_rejected_at_every_cut_point(self) -> None:
        _fitted().save(self.path)
        data = self.path.read_bytes()
        for fraction in (0.1, 0.25, 0.5, 0.75, 0.99):
            with self.subTest(fraction=fraction):
                self.path.write_bytes(data[: int(len(data) * fraction)])
                with self.assertRaises(ValueError):
                    DataCleaner.load(self.path)

    def test_payload_without_a_cleaner_is_rejected(self) -> None:
        joblib.dump({"artifact_version": 2}, self.path)
        with self.assertRaises(ValueError):
            DataCleaner.load(self.path)

    def test_payload_with_the_wrong_object_type_is_rejected(self) -> None:
        joblib.dump({"artifact_version": 2, "cleaner": {"not": "a cleaner"}}, self.path)
        with self.assertRaises(TypeError):
            DataCleaner.load(self.path)

    def test_integrity_record_with_an_unknown_algorithm_is_rejected(self) -> None:
        cleaner = _fitted()
        cleaner.save(self.path)
        payload = joblib.load(self.path)
        payload["manifest"]["integrity"]["algorithm"] = "md5"
        joblib.dump(payload, self.path)
        with self.assertRaises(ArtifactIntegrityError):
            DataCleaner.load(self.path)

    def test_integrity_record_with_a_bad_scope_is_rejected(self) -> None:
        cleaner = _fitted()
        cleaner.save(self.path)
        payload = joblib.load(self.path)
        payload["manifest"]["integrity"]["scope"] = "file"
        joblib.dump(payload, self.path)
        with self.assertRaises(ArtifactIntegrityError):
            DataCleaner.load(self.path)

    def test_integrity_record_with_a_non_string_digest_is_rejected(self) -> None:
        cleaner = _fitted()
        cleaner.save(self.path)
        payload = joblib.load(self.path)
        payload["manifest"]["integrity"]["digest"] = None
        joblib.dump(payload, self.path)
        with self.assertRaises(ArtifactIntegrityError):
            DataCleaner.load(self.path)

    def test_non_dict_integrity_record_is_treated_as_a_mismatch(self) -> None:
        cleaner = _fitted()
        cleaner.save(self.path)
        payload = joblib.load(self.path)
        payload["manifest"]["integrity"] = "not-a-record"
        joblib.dump(payload, self.path)
        with self.assertRaises(ArtifactIntegrityError):
            DataCleaner.load(self.path)


class InterruptedWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.directory = Path(self._directory.name)
        self.path = self.directory / "cleaner.joblib"

    def test_partial_write_leaves_no_target_and_no_temporary_files(self) -> None:
        cleaner = _fitted()

        def partial_dump(payload: object, path: str | Path, **kwargs: object) -> None:
            Path(path).write_bytes(b"partial")
            raise OSError("disk full")

        with (
            mock.patch("data_cleaner.cleaner.joblib.dump", side_effect=partial_dump),
            self.assertRaises(OSError),
        ):
            cleaner.save(self.path)

        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_failed_replace_keeps_the_previous_artifact(self) -> None:
        cleaner = _fitted()
        cleaner.save(self.path)
        original = self.path.read_bytes()

        with (
            mock.patch(
                "data_cleaner.cleaner.os.replace", side_effect=OSError("locked")
            ),
            self.assertRaises(OSError),
        ):
            cleaner.save(self.path)

        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_successful_save_leaves_only_the_target(self) -> None:
        _fitted().save(self.path)
        self.assertTrue(self.path.exists())
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_save_creates_missing_parent_directories(self) -> None:
        nested = self.directory / "a" / "b" / "cleaner.joblib"
        _fitted().save(nested)
        self.assertTrue(nested.exists())
        self.assertEqual(DataCleaner.load(nested).__class__, DataCleaner)


class ContractCorruptionTests(unittest.TestCase):
    def test_invalid_json_is_rejected(self) -> None:
        with self.assertRaises(json.JSONDecodeError):
            DataContract.from_json("{not json")

    def test_non_object_json_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            DataContract.from_json("[1, 2, 3]")

    def test_newer_contract_version_is_refused(self) -> None:
        with self.assertRaises(ContractVersionError):
            DataContract.from_dict({"version": 999, "columns": []})

    def test_negative_contract_version_is_refused(self) -> None:
        with self.assertRaises(ContractVersionError):
            DataContract.from_dict({"version": -1, "columns": []})

    def test_boolean_contract_version_is_refused(self) -> None:
        with self.assertRaises(ContractVersionError):
            DataContract.from_dict({"version": True, "columns": []})

    def test_non_list_columns_are_rejected(self) -> None:
        with self.assertRaises(TypeError):
            DataContract.from_dict({"version": 1, "columns": "not-a-list"})

    def test_malformed_column_specs_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            DataContract.from_dict({"version": 1, "columns": [{"name": ""}]})
        with self.assertRaises(TypeError):
            DataContract.from_dict({"version": 1, "columns": [42]})

    def test_unversioned_payload_migrates(self) -> None:
        contract = DataContract.from_dict(
            {"columns": [{"name": "a", "dtype": "float64"}]}
        )
        self.assertEqual(contract.version, 1)
        self.assertEqual(contract.columns[0].name, "a")


if __name__ == "__main__":
    unittest.main()
