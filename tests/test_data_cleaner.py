from __future__ import annotations

import json
import pickle
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest import mock

import joblib
import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder

import data_cleaner
from data_cleaner import (
    CONTRACT_VERSION,
    ArtifactCompatibilityError,
    ArtifactIntegrityError,
    CleanerConfig,
    CleaningDecision,
    ColumnSpec,
    ContractVersionError,
    DataCleaner,
    DataContract,
    DriftReport,
    TransformReport,
    assert_content_stable,
    assert_frame_clean,
    assert_schema_stable,
    combine_drift_reports,
    compare_fingerprints,
    content_fingerprint,
    dataset_summary,
    drop_duplicate_rows,
    fingerprint_dataframe,
    profile_dataframe,
)


def _export_sort_key(name: str) -> tuple[int, str]:
    """Mirror ruff's isort-style ``__all__`` order: constants, classes, functions."""
    if name.isupper():
        return (0, name)
    if name[0].isupper():
        return (1, name)
    return (2, name)


def sample_data(seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = 120
    age = rng.integers(22, 60, rows)
    salary = rng.normal(70_000, 18_000, rows)
    experience = rng.integers(0, 35, rows)
    department = rng.choice(["IT", "HR", "Finance"], rows)
    signup = pd.to_datetime("2023-01-01") + pd.to_timedelta(
        rng.integers(0, 365, rows), unit="D"
    )
    target = 50 + 0.2 * (age - 40) + 0.08 * (experience - 10) + rng.normal(0, 3, rows)
    frame = pd.DataFrame(
        {
            "Age": age,
            "Salary": salary,
            "Experience": experience,
            "Department": department,
            "IsActive": rng.choice([True, False], rows),
            "SignupDate": signup,
            "Constant": "same",
            "Target": np.clip(target, 0, 100),
        }
    )
    frame["IsActive"] = frame["IsActive"].astype("boolean")
    frame.loc[frame.sample(8, random_state=seed).index, "Age"] = np.nan
    frame.loc[frame.sample(8, random_state=seed + 1).index, "Salary"] = np.nan
    frame.loc[frame.sample(6, random_state=seed + 2).index, "Department"] = None
    frame.loc[frame.sample(5, random_state=seed + 3).index, "SignupDate"] = None
    missing_active = frame.sample(5, random_state=seed + 4).index
    frame.loc[missing_active, "IsActive"] = pd.NA
    frame.loc[0:2, "Salary"] = 5_000_000
    frame.loc[3, "Department"] = "Legal"
    return frame


def sample_config(**kwargs: Any) -> CleanerConfig:
    defaults: dict[str, Any] = {
        "numeric_columns": ("Salary",),
        "datetime_columns": ("SignupDate",),
        "add_missing_indicators": True,
        "drop_constant_columns": True,
        "cap_outliers": True,
    }
    defaults.update(kwargs)
    return CleanerConfig(**defaults)


class DataCleanerTests(unittest.TestCase):
    def setUp(self) -> None:
        frame = sample_data()
        self.features = frame.drop(columns=["Target"])
        self.target = frame["Target"]

    def config(self, **kwargs: Any) -> CleanerConfig:
        return sample_config(**kwargs)

    def test_fit_transform_has_no_missing_or_infinity(self) -> None:
        cleaner = DataCleaner(self.config())
        cleaned = cleaner.fit_transform(self.features)
        assert_frame_clean(cleaned)
        self.assertNotIn("SignupDate", cleaned.columns)
        self.assertIn("SignupDate__month", cleaned.columns)
        self.assertNotIn("Constant", cleaned.columns)
        self.assertTrue((cleaned["Salary"] < 1_000_000).all())

    def test_transform_does_not_mutate_input_and_is_idempotent(self) -> None:
        cleaner = DataCleaner(self.config()).fit(self.features)
        before = self.features.copy(deep=True)
        once = cleaner.transform(self.features)
        twice = cleaner.transform(self.features)
        pd.testing.assert_frame_equal(self.features, before)
        pd.testing.assert_frame_equal(once, twice)

    def test_outlier_bounds_are_fit_only(self) -> None:
        cleaner = DataCleaner(self.config(cap_outliers=False)).fit(self.features)
        cleaned = cleaner.transform(self.features)
        self.assertTrue((cleaned["Salary"] > 1_000_000).any())

    def test_outlier_capping_is_opt_in(self) -> None:
        frame = pd.DataFrame({"value": [*range(1, 21), 1000.0]})
        default = DataCleaner(CleanerConfig()).fit(frame)
        self.assertFalse(default.config.cap_outliers)
        self.assertEqual(default.transform(frame)["value"].max(), 1000.0)

        capped = DataCleaner(CleanerConfig(cap_outliers=True)).fit(frame)
        self.assertLess(capped.transform(frame)["value"].max(), 1000.0)

    def test_outlier_columns_selects_only_named_columns(self) -> None:
        frame = pd.DataFrame(
            {
                "a": [*range(1, 21), 1000.0],
                "b": [*range(1, 21), 1000.0],
            }
        )
        config = CleanerConfig(
            numeric_columns=("a", "b"),
            outlier_columns=("a",),
        )
        cleaner = DataCleaner(config).fit(frame)
        cleaned = cleaner.transform(frame)
        self.assertLess(cleaned["a"].max(), 1000.0)
        self.assertEqual(cleaned["b"].max(), 1000.0)
        self.assertEqual(
            list(cleaner.outlier_summary().set_index("column").loc["b", ["method"]]),
            ["disabled"],
        )

    def test_outlier_columns_must_be_numeric(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0], "label": ["x", "y"]})
        config = CleanerConfig(outlier_columns=("label",))
        with self.assertRaises(ValueError):
            DataCleaner(config).fit(frame)

    def test_fit_learns_only_from_training_data(self) -> None:
        train = self.features.iloc[:80].copy()
        test = self.features.iloc[80:].copy()
        cleaner = DataCleaner(self.config()).fit(train)
        salary_fill = cleaner.fill_values_["Salary"]

        probe = test.copy()
        probe["Salary"] = 9_999_999.0
        _ = cleaner.transform(probe)
        self.assertEqual(cleaner.fill_values_["Salary"], salary_fill)

    def test_unseen_columns_are_ignored_and_missing_columns_fail(self) -> None:
        cleaner = DataCleaner(self.config()).fit(self.features)
        with_extra = self.features.assign(Unplanned="yes")
        transformed = cleaner.transform(with_extra)
        self.assertNotIn("Unplanned", transformed.columns)

        with self.assertRaises(ValueError):
            cleaner.transform(self.features.drop(columns=["Age"]))

    def test_unseen_category_policy(self) -> None:
        cleaner = DataCleaner(self.config(unseen_category="fill")).fit(self.features)
        probe = self.features.copy()
        probe.loc[0, "Department"] = "NeverSeen"
        transformed = cleaner.transform(probe)
        self.assertEqual(
            transformed.loc[0, "Department"],
            cleaner.config.categorical_fill_value,
        )

    def test_save_load_roundtrip(self) -> None:
        cleaner = DataCleaner(self.config()).fit(self.features)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            restored = DataCleaner.load(path)
            pd.testing.assert_frame_equal(
                cleaner.transform(self.features),
                restored.transform(self.features),
            )

    def test_sklearn_clone_and_pipeline(self) -> None:
        cleaner = DataCleaner(self.config())
        cloned = clone(cleaner)
        self.assertEqual(cloned.config, cleaner.config)

        numeric = list(cloned.config.numeric_columns)
        categorical = ["Department"]
        boolean = ["IsActive"]
        pipeline = Pipeline(
            [
                ("cleaner", cleaner),
                (
                    "features",
                    ColumnTransformer(
                        [
                            (
                                "num",
                                "passthrough",
                                numeric,
                            ),
                            ("bool", "passthrough", boolean),
                            (
                                "cat",
                                OneHotEncoder(
                                    handle_unknown="ignore", sparse_output=False
                                ),
                                categorical,
                            ),
                        ],
                        remainder="drop",
                    ),
                ),
                ("model", Ridge(alpha=1.0)),
            ]
        )
        pipeline.fit(self.features, self.target)
        predictions = pipeline.predict(self.features)
        self.assertEqual(len(predictions), len(self.features))

    def test_helpers(self) -> None:
        report = profile_dataframe(self.features)
        summary = dataset_summary(self.features)
        deduplicated, removed = drop_duplicate_rows(
            pd.concat([self.features, self.features.head(3)], ignore_index=True)
        )
        self.assertEqual(len(report), self.features.shape[1])
        self.assertEqual(summary["columns"], self.features.shape[1])
        self.assertEqual(removed, 3)
        self.assertEqual(len(deduplicated), len(self.features))


class ContractTests(unittest.TestCase):
    def test_inferred_contract_reports_extra_column(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": ["x", "y", "x"]})
        cleaner = DataCleaner(CleanerConfig()).fit(frame)
        self.assertIsNotNone(cleaner.fitted_contract())
        cleaner.transform(frame.assign(extra="e"))
        report = cleaner.drift_report()
        self.assertIn("unexpected_column", set(report["check"]))

    def test_datetime_column_declared_as_text_reports_no_dtype_drift(self) -> None:
        frame = pd.DataFrame({"joined": ["2020-01-01", "2020-06-15", None]})
        cleaner = DataCleaner(CleanerConfig(datetime_columns=("joined",))).fit(frame)
        contract = cleaner.fitted_contract()
        assert contract is not None
        spec = contract.spec_for("joined")
        assert spec is not None
        self.assertEqual(spec.role, "datetime")
        self.assertEqual(spec.dtype, "categorical")

        cleaned, report = cleaner.transform_with_report(frame)
        self.assertEqual(len(cleaned), len(frame))
        self.assertNotIn("dtype_change", set(report.findings["check"]))

    def test_inferred_contract_still_reports_a_real_dtype_change(self) -> None:
        frame = pd.DataFrame({"amount": [1.0, 2.0, 3.0]})
        cleaner = DataCleaner(CleanerConfig(numeric_columns=("amount",))).fit(frame)

        _, report = cleaner.transform_with_report(
            pd.DataFrame({"amount": ["not-a-number", "still-not"]})
        )
        self.assertIn("dtype_change", set(report.findings["check"]))

    def test_id_role_is_not_numeric_imputed_or_capped(self) -> None:
        frame = pd.DataFrame(
            {"customer_id": [1001, 1002, 9_999_999], "amount": [10.0, 20.0, 30.0]}
        )
        contract = DataContract(columns=(ColumnSpec("customer_id", role="id"),))
        cleaner = DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        self.assertNotIn("customer_id", cleaner.numeric_columns_)

        out = cleaner.transform(frame)
        self.assertEqual(set(out["customer_id"]), {"1001", "1002", "9999999"})
        self.assertTrue(
            out["customer_id"].map(lambda value: isinstance(value, str)).all()
        )
        self.assertTrue(cleaner.drift_report().empty)

        probe = frame.copy()
        probe.loc[0, "customer_id"] = None
        transformed = cleaner.transform(probe)
        self.assertEqual(transformed.loc[0, "customer_id"], "Unknown")

    def test_ignore_role_drops_column(self) -> None:
        frame = pd.DataFrame({"keep": [1.0, 2.0], "meta": ["a", "b"]})
        contract = DataContract(columns=(ColumnSpec("meta", role="ignore"),))
        cleaner = DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        self.assertNotIn("meta", list(cleaner.get_feature_names_out()))
        out = cleaner.transform(frame.drop(columns=["meta"]))
        self.assertNotIn("meta", out.columns)

    def test_fit_rejects_missing_required_contract_column(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0]})
        contract = DataContract(
            columns=(
                ColumnSpec("a", role="numeric"),
                ColumnSpec("b", role="numeric"),
            )
        )
        with self.assertRaises(ValueError) as ctx:
            DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        message = str(ctx.exception)
        self.assertIn("missing required contract columns", message)
        self.assertIn("b", message)

    def test_fit_and_transform_allow_missing_optional_column(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0]})
        contract = DataContract(
            columns=(
                ColumnSpec("a", role="numeric"),
                ColumnSpec("b", role="numeric", required=False),
            )
        )
        cleaner = DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        out = cleaner.transform(frame)
        self.assertIn("a", out.columns)
        self.assertNotIn("b", out.columns)
        self.assertTrue(cleaner.drift_report().empty)

    def test_ignored_column_is_not_required_at_fit(self) -> None:
        frame = pd.DataFrame({"keep": [1.0, 2.0]})
        contract = DataContract(columns=(ColumnSpec("meta", role="ignore"),))
        cleaner = DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        self.assertIn("keep", cleaner.transform(frame).columns)

    def test_optional_column_serialization_roundtrip(self) -> None:
        contract = DataContract(
            columns=(ColumnSpec("note", role="text", required=False),)
        )
        restored = DataContract.from_json(contract.to_json())
        spec = restored.spec_for("note")
        self.assertIsNotNone(spec)
        self.assertFalse(spec.required)  # type: ignore[union-attr]

        frame = pd.DataFrame({"plan": ["free", "pro", "free"]})
        contract = DataContract(
            columns=(
                ColumnSpec("plan", role="category", allowed_values=("free", "pro")),
            )
        )
        cleaner = DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        probe = pd.DataFrame({"plan": ["free", "pro", "enterprise"]})
        cleaner.transform(probe)  # default on_drift="warn" must not raise
        report = cleaner.drift_report()
        self.assertIn("unexpected_category", set(report["check"]))

    def test_on_drift_raise_for_range_violation(self) -> None:
        frame = pd.DataFrame({"age": [10.0, 20.0, 30.0]})
        contract = DataContract(
            columns=(ColumnSpec("age", role="numeric", min_value=0, max_value=120),)
        )
        cleaner = DataCleaner(CleanerConfig(contract=contract, on_drift="raise")).fit(
            frame
        )
        with self.assertRaises(ValueError):
            cleaner.transform(pd.DataFrame({"age": [10.0, 500.0]}))

    def test_on_drift_ignore_does_not_raise(self) -> None:
        frame = pd.DataFrame({"age": [10.0, 20.0, 30.0]})
        contract = DataContract(
            columns=(ColumnSpec("age", role="numeric", min_value=0, max_value=120),)
        )
        cleaner = DataCleaner(CleanerConfig(contract=contract, on_drift="ignore")).fit(
            frame
        )
        out = cleaner.transform(pd.DataFrame({"age": [500.0]}))
        self.assertEqual(len(out), 1)
        self.assertGreaterEqual(cleaner.drift_report().shape[0], 1)

    def test_contract_serialization_roundtrip(self) -> None:
        contract = DataContract(
            columns=(
                ColumnSpec("id", role="id", preserve_leading_zeros=True),
                ColumnSpec("age", role="numeric", min_value=0, max_value=120),
                ColumnSpec("plan", role="category", allowed_values=("free", "pro")),
            ),
            strict=True,
        )
        restored = DataContract.from_json(contract.to_json())
        self.assertEqual(restored.to_dict(), contract.to_dict())
        self.assertTrue(restored.strict)
        self.assertEqual(restored.spec_for("age").role, "numeric")  # type: ignore[union-attr]

    def test_contract_version_is_serialized_and_migrated(self) -> None:
        contract = DataContract(columns=(ColumnSpec("a"),))
        payload = contract.to_dict()
        self.assertEqual(payload["version"], CONTRACT_VERSION)

        legacy = {key: value for key, value in payload.items() if key != "version"}
        restored = DataContract.from_dict(legacy)
        self.assertEqual(restored.version, CONTRACT_VERSION)
        self.assertEqual(restored, contract)

    def test_newer_contract_version_is_refused(self) -> None:
        with self.assertRaises(ContractVersionError) as ctx:
            DataContract.from_dict({"version": CONTRACT_VERSION + 1, "columns": []})
        self.assertEqual(ctx.exception.category, "contract_version")
        self.assertIsInstance(ctx.exception, ValueError)

        with self.assertRaises(ContractVersionError):
            DataContract(columns=(), version=CONTRACT_VERSION + 1)

    def test_invalid_spec_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ColumnSpec("x", role="not-a-role")
        with self.assertRaises(ValueError):
            ColumnSpec("x", pattern="[unclosed")

    def test_contract_unique_ignores_missing_values(self) -> None:
        contract = DataContract(columns=(ColumnSpec("id", unique=True),))

        with_nulls = contract.check(pd.DataFrame({"id": [1.0, None, 2.0]}))
        self.assertNotIn("duplicate_values", set(with_nulls.findings["check"]))

        duplicated = contract.check(pd.DataFrame({"id": [1.0, 1.0, None]}))
        self.assertIn("duplicate_values", set(duplicated.findings["check"]))

    def test_missing_column_still_raises_with_drift_details(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0], "b": [3.0, 4.0]})
        cleaner = DataCleaner(CleanerConfig()).fit(frame)
        with self.assertRaises(ValueError) as ctx:
            cleaner.transform(frame.drop(columns=["b"]))
        self.assertIn("missing required columns", str(ctx.exception))

    def test_missing_fitted_column_is_fatal_for_every_drift_policy(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0], "b": [3.0, 4.0]})
        for policy in ("raise", "warn", "ignore"):
            cleaner = DataCleaner(CleanerConfig(on_drift=policy)).fit(frame)
            with self.assertRaises(ValueError) as ctx:
                cleaner.transform(frame.drop(columns=["b"]))
            self.assertIn("always fatal", str(ctx.exception))


class AuditTests(unittest.TestCase):
    """Decision log and artifact manifest behavior."""

    def setUp(self) -> None:
        frame = sample_data()
        self.features = frame.drop(columns=["Target"])
        self.cleaner = DataCleaner(sample_config()).fit(self.features)

    def test_cleaning_decision_to_dict(self) -> None:
        decision = CleaningDecision(
            column="age",
            action="impute",
            reason="median imputation",
            source="learned",
            before=2,
            after=30.0,
        )
        self.assertEqual(
            decision.to_dict(),
            {
                "column": "age",
                "action": "impute",
                "reason": "median imputation",
                "source": "learned",
                "before": 2,
                "after": 30.0,
            },
        )

    def test_decision_log_has_expected_shape_and_actions(self) -> None:
        log = self.cleaner.decision_log()
        self.assertEqual(
            list(log.columns),
            ["column", "action", "reason", "source", "before", "after"],
        )
        self.assertFalse(log.empty)
        actions = set(log["action"])
        for expected in {
            "infer_contract",
            "impute",
            "cap_outliers",
            "expand_datetime",
            "add_missing_indicator",
            "drop_column",
            "finalize_schema",
        }:
            self.assertIn(expected, actions, expected)
        self.assertTrue((log["reason"].astype(str).str.len() > 0).all())
        self.assertTrue(
            set(log["source"]).issubset(
                {"learned", "config", "contract", "default", "inferred"}
            )
        )
        constant_rows = log[log["column"] == "Constant"]
        self.assertIn("drop_column", set(constant_rows["action"]))

    def test_decision_log_marks_contract_sources(self) -> None:
        frame = pd.DataFrame(
            {
                "customer_id": [1001, 1002],
                "amount": [10.0, 20.0],
                "notes": ["a", "b"],
            }
        )
        contract = DataContract(
            columns=(
                ColumnSpec("customer_id", role="id"),
                ColumnSpec("notes", role="ignore"),
            )
        )
        cleaner = DataCleaner(CleanerConfig(contract=contract)).fit(frame)
        log = cleaner.decision_log()

        use_contract = log[log["action"] == "use_contract"]
        self.assertEqual(len(use_contract), 1)

        id_rows = log[
            (log["column"] == "customer_id") & (log["action"] == "stringify_identifier")
        ]
        self.assertEqual(len(id_rows), 1)
        self.assertEqual(id_rows.iloc[0]["source"], "contract")

        ignored = log[(log["column"] == "notes") & (log["action"] == "drop_column")]
        self.assertEqual(len(ignored), 1)
        self.assertEqual(ignored.iloc[0]["source"], "contract")

    def test_manifest_is_json_serializable_and_complete(self) -> None:
        manifest: dict[str, Any] = self.cleaner.to_manifest(
            self.features, include_fingerprint=True
        )
        json.dumps(manifest)

        self.assertEqual(manifest["library_version"], data_cleaner.__version__)
        self.assertEqual(manifest["artifact_version"], 2)
        self.assertEqual(
            manifest["environment"]["universal_data_cleaner"],
            data_cleaner.__version__,
        )
        self.assertIsInstance(manifest["config"], dict)
        self.assertIsNotNone(manifest["contract"])
        self.assertTrue(manifest["input_schema"])
        self.assertEqual(
            manifest["output_columns"],
            list(self.cleaner.get_feature_names_out()),
        )
        self.assertEqual(manifest["fitted"]["n_features_in"], self.features.shape[1])
        self.assertEqual(len(manifest["fingerprint"]), 64)
        self.assertTrue(manifest["decisions"])
        self.assertEqual(
            self.cleaner.artifact_manifest()["output_columns"],
            list(self.cleaner.get_feature_names_out()),
        )

    def test_manifest_fingerprint_requires_source(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0]})
        config = sample_config(numeric_columns=("a",), datetime_columns=())
        cleaner = DataCleaner(config).fit(frame)
        with self.assertRaises(ValueError):
            cleaner.to_manifest(include_fingerprint=True)

        fingerprinted = DataCleaner(
            sample_config(
                numeric_columns=("a",),
                datetime_columns=(),
                fingerprint_on_fit=True,
            )
        ).fit(frame)
        manifest: dict[str, Any] = fingerprinted.to_manifest(include_fingerprint=True)
        self.assertEqual(manifest["fingerprint"], fingerprinted.training_fingerprint_)
        self.assertEqual(len(fingerprinted.fingerprint(frame)), 64)

    def test_artifact_manifest_roundtrip_and_backfill(self) -> None:
        frame = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config(fingerprint_on_fit=True)).fit(frame)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            saved_manifest = payload["manifest"]

            restored = DataCleaner.load(path)
            self.assertEqual(restored.artifact_manifest(), saved_manifest)
            self.assertEqual(
                restored.training_fingerprint_, cleaner.training_fingerprint_
            )
            self.assertFalse(restored.decision_log().empty)

            legacy_cleaner = payload["cleaner"]
            for attribute in ("decisions_", "input_schema_", "training_fingerprint_"):
                legacy_cleaner.__dict__.pop(attribute, None)
            payload.pop("manifest")
            payload["artifact_version"] = 1
            payload["library_version"] = "2.2.0"
            joblib.dump(payload, path, compress=3)

            with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
                legacy = DataCleaner.load(path, allow_incompatible=True)
        messages = "\n".join(logs.output)
        self.assertIn("no manifest", messages)
        self.assertIn("no decision log", messages)
        self.assertIn("Artifact version", messages)
        self.assertTrue(legacy.decision_log().empty)
        self.assertIsNotNone(legacy.artifact_manifest())

    def test_incompatible_artifact_version_is_refused(self) -> None:
        frame = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(frame)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            payload["artifact_version"] = 1
            joblib.dump(payload, path, compress=3)

            with self.assertRaises(ArtifactCompatibilityError):
                DataCleaner.load(path)
            with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
                restored = DataCleaner.load(path, allow_incompatible=True)
            self.assertIn("Artifact version", "\n".join(logs.output))
            self.assertIsInstance(restored, DataCleaner)
            skipped = DataCleaner.load(path, verify_version=False)
            self.assertIsInstance(skipped, DataCleaner)

    def test_incompatible_library_major_is_refused(self) -> None:
        frame = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(frame)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            payload["library_version"] = "3.0.0"
            joblib.dump(payload, path, compress=3)

            with self.assertRaises(ArtifactCompatibilityError) as ctx:
                DataCleaner.load(path)
            self.assertIn("3.0.0", str(ctx.exception))
            restored = DataCleaner.load(path, allow_incompatible=True)
            self.assertIsInstance(restored, DataCleaner)


class FingerprintTests(unittest.TestCase):
    """Stable lineage fingerprints and schema-stability assertions."""

    def test_fingerprint_is_stable_and_sensitive(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": ["x", "y", "x"]})
        first = fingerprint_dataframe(frame)
        self.assertEqual(first, fingerprint_dataframe(frame.copy()))
        self.assertEqual(len(first), 64)
        self.assertNotEqual(
            first, fingerprint_dataframe(frame.assign(a=[1.0, 2.0, 4.0]))
        )
        self.assertNotEqual(first, fingerprint_dataframe(frame[["b", "a"]]))
        self.assertNotEqual(first, fingerprint_dataframe(frame, columns=["a"]))

    def test_fingerprint_validation(self) -> None:
        frame = pd.DataFrame({"a": [1.0]})
        with self.assertRaises(TypeError):
            fingerprint_dataframe([1, 2])  # type: ignore[arg-type]
        with self.assertRaises(KeyError):
            fingerprint_dataframe(frame, columns=["missing"])
        duplicates = pd.DataFrame([[1, 2]], columns=["a", "a"])
        with self.assertRaises(ValueError):
            fingerprint_dataframe(duplicates)

    def test_compare_and_assert_schema_stable(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0]})
        expected = fingerprint_dataframe(frame)
        self.assertTrue(compare_fingerprints(expected, expected))
        self.assertFalse(compare_fingerprints(expected, "0" * 64))

        assert_schema_stable(frame, expected)
        with self.assertRaises(ValueError):
            assert_schema_stable(frame.assign(a=[9.0, 2.0]), expected)


class ContentFingerprintTests(unittest.TestCase):
    """Exact content fingerprints for integrity checks."""

    def test_content_fingerprint_is_stable_and_exact(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": ["x", "y", "x"]})
        first = content_fingerprint(frame)
        self.assertEqual(first, content_fingerprint(frame.copy()))
        self.assertEqual(len(first), 64)

        # Row order and a value swap both change the content hash.
        self.assertNotEqual(first, content_fingerprint(frame.iloc[::-1]))
        swapped = frame.assign(a=[2.0, 1.0, 3.0])
        self.assertEqual(fingerprint_dataframe(frame), fingerprint_dataframe(swapped))
        self.assertNotEqual(first, content_fingerprint(swapped))

        # Column order, column subset, and dtype are part of the identity.
        self.assertNotEqual(first, content_fingerprint(frame[["b", "a"]]))
        self.assertNotEqual(first, content_fingerprint(frame, columns=["a"]))
        self.assertNotEqual(
            content_fingerprint(frame),
            content_fingerprint(frame.astype({"a": "int64"})),
        )

    def test_content_fingerprint_preserves_large_integers(self) -> None:
        values = np.array([2**53, 2**53 + 1], dtype=np.int64)
        frame = pd.DataFrame({"id": values})
        self.assertNotEqual(
            content_fingerprint(frame),
            content_fingerprint(frame.assign(id=values[::-1].copy())),
        )
        self.assertNotEqual(
            content_fingerprint(frame),
            content_fingerprint(frame.astype({"id": "uint64"})),
        )

    def test_content_fingerprint_handles_nullable_and_special_dtypes(self) -> None:
        frame = pd.DataFrame(
            {
                "num": pd.array([1.0, None, np.nan], dtype="Float64"),
                "int": pd.array([1, None, 3], dtype="Int64"),
                "cat": pd.Categorical(
                    ["a", None, "b"], categories=["a", "b"], ordered=True
                ),
                "when": pd.Series(
                    [pd.Timestamp("2024-01-01"), pd.NaT, pd.Timestamp("2024-02-01")]
                ),
                "text": pd.array(["x", None, "y"], dtype="string"),
                "flag": pd.array([True, None, False], dtype="boolean"),
            }
        )
        first = content_fingerprint(frame)
        self.assertEqual(first, content_fingerprint(frame.copy()))
        self.assertNotEqual(
            first, content_fingerprint(frame.assign(int=pd.array([1, 2, 3], "Int64")))
        )
        self.assertNotEqual(
            first,
            content_fingerprint(
                frame.assign(cat=pd.Categorical(["b", None, "a"], ["a", "b"], True))
            ),
        )

        utc = pd.Series(pd.to_datetime(["2024-01-01"]).tz_localize("UTC"))
        tokyo = utc.dt.tz_convert("Asia/Tokyo")
        # The same instant expressed in another timezone is the same content.
        self.assertEqual(
            content_fingerprint(pd.DataFrame({"t": utc})),
            content_fingerprint(pd.DataFrame({"t": tokyo})),
        )
        shifted = tokyo + pd.Timedelta(hours=1)
        self.assertNotEqual(
            content_fingerprint(pd.DataFrame({"t": utc})),
            content_fingerprint(pd.DataFrame({"t": shifted})),
        )

    def test_content_fingerprint_index_is_opt_in(self) -> None:
        frame = pd.DataFrame({"a": [1, 2]})
        relabeled = frame.set_axis(["r1", "r2"])
        self.assertEqual(content_fingerprint(frame), content_fingerprint(relabeled))
        self.assertNotEqual(
            content_fingerprint(frame, include_index=True),
            content_fingerprint(relabeled, include_index=True),
        )

    def test_content_fingerprint_validation(self) -> None:
        frame = pd.DataFrame({"a": [1.0]})
        with self.assertRaises(TypeError):
            content_fingerprint([1, 2])  # type: ignore[arg-type]
        with self.assertRaises(KeyError):
            content_fingerprint(frame, columns=["missing"])
        duplicates = pd.DataFrame([[1, 2]], columns=["a", "a"])
        with self.assertRaises(ValueError):
            content_fingerprint(duplicates)

    def test_assert_content_stable(self) -> None:
        frame = pd.DataFrame({"a": [1.0, 2.0]})
        expected = content_fingerprint(frame)
        assert_content_stable(frame, expected)
        with self.assertRaises(ValueError):
            assert_content_stable(frame.assign(a=[2.0, 1.0]), expected)


class PackageTests(unittest.TestCase):
    """Guardrails for the packaged (multi-module) layout."""

    def test_public_api_is_complete(self) -> None:
        for name in (
            "CleanerConfig",
            "CleaningDecision",
            "ColumnSpec",
            "Contract",
            "ContractVersionError",
            "DataCleaner",
            "DataContract",
            "DeduplicationReport",
            "DriftReport",
            "Expectation",
            "JoinDiagnosis",
            "ReferentialIntegrityReport",
            "ValidationReport",
            "ValidationResult",
            "assert_content_stable",
            "assert_frame_clean",
            "assert_schema_stable",
            "between",
            "check_referential_integrity",
            "compare_fingerprints",
            "content_fingerprint",
            "dataset_summary",
            "deduplicate_by_business_key",
            "diagnose_join",
            "drop_duplicate_rows",
            "fingerprint_dataframe",
            "has_dtype",
            "in_set",
            "matches_pattern",
            "not_null",
            "profile_dataframe",
            "row_count_between",
            "unique",
            "validate",
        ):
            self.assertTrue(hasattr(data_cleaner, name), name)
        self.assertRegex(data_cleaner.__version__, r"^\d+\.\d+\.\d+")

    def test_error_categories_are_stable(self) -> None:
        self.assertEqual(ArtifactCompatibilityError.category, "artifact_compatibility")
        self.assertEqual(ArtifactIntegrityError.category, "artifact_integrity")
        self.assertEqual(ContractVersionError.category, "contract_version")
        self.assertIsInstance(ContractVersionError("x"), ValueError)
        self.assertIsInstance(ArtifactCompatibilityError("x"), RuntimeError)

    def test_all_exports_are_sorted_unique_and_importable(self) -> None:
        names = list(data_cleaner.__all__)
        self.assertEqual(names, sorted(names, key=_export_sort_key))
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertTrue(hasattr(data_cleaner, name), name)

    def test_typed_marker_is_installed(self) -> None:
        package_dir = Path(data_cleaner.__file__).parent
        self.assertTrue((package_dir / "py.typed").is_file())

    def test_legacy_flat_module_artifact_loads(self) -> None:
        """An artifact pickled by the pre-2.2.0 single-module layout still loads.

        Before the package split, every public class lived in a flat
        ``data_cleaner`` module, so pickles referenced ``data_cleaner.DataCleaner``
        and friends. We reproduce that layout by temporarily remapping the
        classes' ``__module__`` while saving, which keeps the test independent of
        the pandas version and therefore safe across the whole test matrix.
        """
        train = pd.DataFrame(
            {
                "customer_id": [1, 2, 3, 4, 5],
                "age": [25.0, None, 35.0, 40.0, 29.0],
                "city": ["NY", "LA", "NY", None, "SF"],
                "active": [True, False, True, True, False],
                "joined": pd.to_datetime(
                    [
                        "2020-01-01",
                        "2020-06-15",
                        "2021-03-10",
                        "2021-12-31",
                        "2019-07-04",
                    ]
                ),
            }
        )
        cleaner = DataCleaner(CleanerConfig(datetime_columns=("joined",))).fit(train)

        legacy_classes = (
            CleanerConfig,
            CleaningDecision,
            ColumnSpec,
            DataContract,
            DataCleaner,
            DriftReport,
        )
        original_modules = {cls: cls.__module__ for cls in legacy_classes}
        try:
            for cls in legacy_classes:
                cls.__module__ = "data_cleaner"

            blob = pickle.dumps(cleaner)
            self.assertIn(b"data_cleaner", blob)
            self.assertNotIn(b"data_cleaner.cleaner", blob)

            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "legacy_flat.joblib"
                cleaner.save(path)

                payload = joblib.load(path)
                payload["library_version"] = "2.1.0"
                joblib.dump(payload, path, compress=3)

                with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
                    restored = DataCleaner.load(path)
        finally:
            for cls, module in original_modules.items():
                cls.__module__ = module

        self.assertTrue(any("2.1.0" in line for line in logs.output))
        self.assertNotEqual(data_cleaner.__version__, "2.1.0")

        frame = pd.DataFrame(
            {
                "customer_id": [10, 11],
                "age": [None, 41.0],
                "city": ["NY", "BOS"],
                "active": [True, False],
                "joined": pd.to_datetime(["2022-05-01", "2023-02-14"]),
            }
        )
        cleaned = restored.transform(frame)
        assert_frame_clean(cleaned)
        self.assertEqual(len(cleaned), len(frame))
        self.assertEqual(
            list(cleaned.columns),
            [
                "customer_id",
                "age",
                "city",
                "active",
                "joined__year",
                "joined__month",
                "joined__day",
                "joined__dayofweek",
            ],
        )
        self.assertFalse(cleaned["age"].isna().any())


class ProductionHardeningTests(unittest.TestCase):
    def test_integer_dtype_is_preserved_when_safe(self) -> None:
        frame = pd.DataFrame(
            {
                "count": [1, 2, 3, 4, 5],
                "value": [1.5, 2.5, 3.5, 4.5, 5.5],
            }
        )
        cleaner = DataCleaner(CleanerConfig(numeric_columns=("count", "value"))).fit(
            frame
        )

        cleaned = cleaner.transform(frame)

        self.assertTrue(pd.api.types.is_integer_dtype(cleaned["count"]))
        self.assertTrue(pd.api.types.is_float_dtype(cleaned["value"]))
        self.assertEqual(cleaned["count"].tolist(), [1, 2, 3, 4, 5])

    def test_integer_preservation_falls_back_on_fractional_bounds(self) -> None:
        frame = pd.DataFrame({"count": [1, 2, 2, 3, 100]})
        cleaner = DataCleaner(
            CleanerConfig(numeric_columns=("count",), cap_outliers=True)
        ).fit(frame)

        cleaned = cleaner.transform(frame)

        self.assertTrue(pd.api.types.is_float_dtype(cleaned["count"]))
        self.assertLess(cleaned["count"].max(), 100)

    def test_large_integers_are_preserved_exactly(self) -> None:
        boundary = 2**53
        frame = pd.DataFrame({"id": [boundary + 1, boundary + 3]})
        cleaner = DataCleaner(CleanerConfig(numeric_columns=("id",))).fit(frame)

        cleaned = cleaner.transform(frame)

        self.assertTrue(pd.api.types.is_integer_dtype(cleaned["id"]))
        self.assertEqual(cleaned["id"].tolist(), [boundary + 1, boundary + 3])

    def test_precision_check_only_flags_unrepresentable_integers(self) -> None:
        frame = pd.DataFrame({"id": [2**53 + 2, 2**53 + 4], "other": [1, 2]})
        config = CleanerConfig(
            numeric_columns=("id",),
            preserve_integer_dtypes=False,
            on_precision_loss="raise",
        )
        cleaner = DataCleaner(config).fit(frame)
        self.assertTrue(pd.api.types.is_float_dtype(cleaner.transform(frame)["id"]))

    def test_precision_loss_raise_and_warn_policies(self) -> None:
        frame = pd.DataFrame({"id": [2**53 + 1, 2**53 + 3]})
        base: dict[str, Any] = {
            "numeric_columns": ("id",),
            "preserve_integer_dtypes": False,
        }

        with self.assertRaises(ValueError):
            DataCleaner(CleanerConfig(**base, on_precision_loss="raise")).fit(frame)

        with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
            cleaner = DataCleaner(CleanerConfig(**base, on_precision_loss="warn")).fit(
                frame
            )
        self.assertTrue(any("2^53" in line for line in logs.output))
        cleaned = cleaner.transform(frame)
        self.assertTrue(pd.api.types.is_float_dtype(cleaned["id"]))

    def test_transform_with_report_does_not_touch_shared_state(self) -> None:
        features = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(features)
        cleaned_by_transform = cleaner.transform(features)
        shared = cleaner.drift_report_

        cleaned, report = cleaner.transform_with_report(features)

        self.assertIsInstance(report, DriftReport)
        self.assertIs(cleaner.drift_report_, shared)
        pd.testing.assert_frame_equal(cleaned, cleaned_by_transform)

    def test_transform_with_report_is_safe_from_multiple_threads(self) -> None:
        features = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(features)

        def run(_: int) -> pd.DataFrame:
            cleaned, report = cleaner.transform_with_report(features)
            self.assertFalse(report.has_errors)
            return cleaned

        with ThreadPoolExecutor(max_workers=4) as pool:
            frames = list(pool.map(run, range(8)))

        for frame in frames[1:]:
            pd.testing.assert_frame_equal(frames[0], frame)

    def test_failed_save_keeps_the_previous_artifact_and_no_temp_files(self) -> None:
        features = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(features)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            original = path.read_bytes()

            with (
                mock.patch(
                    "data_cleaner.cleaner.joblib.dump",
                    side_effect=OSError("disk full"),
                ),
                self.assertRaises(OSError),
            ):
                cleaner.save(path)

            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_invalid_written_artifact_is_rejected_and_cleaned_up(self) -> None:
        features = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(features)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"

            with (
                mock.patch(
                    "data_cleaner.cleaner.joblib.load",
                    return_value={"unexpected": True},
                ),
                self.assertRaises(ValueError),
            ):
                cleaner.save(path)

            self.assertFalse(path.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_corrupt_or_truncated_artifacts_raise_value_error(self) -> None:
        features = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(features)
        with tempfile.TemporaryDirectory() as directory:
            corrupt = Path(directory) / "corrupt.joblib"
            corrupt.write_bytes(b"not a joblib artifact")
            with self.assertRaises(ValueError):
                DataCleaner.load(corrupt, verify_version=False)

            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            data = path.read_bytes()
            path.write_bytes(data[: len(data) // 2])
            with self.assertRaises(ValueError):
                DataCleaner.load(path)

    def test_environment_mismatch_warns_by_default_and_can_be_strict(self) -> None:
        features = sample_data().drop(columns=["Target"])
        cleaner = DataCleaner(sample_config()).fit(features)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            payload["manifest"]["environment"]["pandas"] = "1.5.0"
            joblib.dump(payload, path, compress=3)

            # The environment was edited on purpose, so the manifest digest no
            # longer matches; this test targets the environment check only.
            with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
                restored = DataCleaner.load(path, verify_integrity=False)
            self.assertTrue(any("pandas" in line for line in logs.output))
            self.assertIsInstance(restored, DataCleaner)

            with self.assertRaises(ArtifactCompatibilityError):
                DataCleaner.load(path, strict_environment=True, verify_integrity=False)


class ArtifactIntegrityTests(unittest.TestCase):
    def _fitted_cleaner(self) -> DataCleaner:
        return DataCleaner(sample_config()).fit(sample_data().drop(columns=["Target"]))

    def test_saved_artifact_embeds_and_verifies_integrity(self) -> None:
        cleaner = self._fitted_cleaner()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            integrity = payload["manifest"]["integrity"]
            self.assertEqual(integrity["algorithm"], "sha256")
            self.assertEqual(integrity["scope"], "manifest")

            restored = DataCleaner.load(path)
            restored_integrity = restored.artifact_manifest()["integrity"]
            assert isinstance(restored_integrity, dict)
            self.assertEqual(restored_integrity["digest"], integrity["digest"])

    def test_tampered_manifest_is_refused(self) -> None:
        cleaner = self._fitted_cleaner()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            payload["manifest"]["fitted"]["n_samples"] = 999
            joblib.dump(payload, path, compress=3)

            with self.assertRaises(ArtifactIntegrityError) as ctx:
                DataCleaner.load(path)
            self.assertEqual(ctx.exception.category, "artifact_integrity")

            skipped = DataCleaner.load(path, verify_integrity=False)
            self.assertIsInstance(skipped, DataCleaner)

    def test_artifact_without_integrity_warns(self) -> None:
        cleaner = self._fitted_cleaner()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cleaner.joblib"
            cleaner.save(path)
            payload = joblib.load(path)
            del payload["manifest"]["integrity"]
            joblib.dump(payload, path, compress=3)

            with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
                restored = DataCleaner.load(path)
            self.assertTrue(any("integrity" in line for line in logs.output))
            self.assertIsInstance(restored, DataCleaner)

    def test_structured_logging_carries_a_stable_event(self) -> None:
        cleaner = self._fitted_cleaner()
        frame = sample_data().drop(columns=["Target"])
        with self.assertLogs("data_cleaner.cleaner", level="WARNING") as logs:
            cleaner.transform_with_report(frame.assign(extra="e"))
        payloads = [
            record.data_cleaner
            for record in logs.records
            if hasattr(record, "data_cleaner")
        ]
        self.assertIn(
            "transform.unexpected_columns", {item["event"] for item in payloads}
        )


class ChunkedTransformTests(unittest.TestCase):
    def setUp(self) -> None:
        self.frame = sample_data().drop(columns=["Target"])
        self.cleaner = DataCleaner(sample_config()).fit(self.frame)

    def _chunks(self, size: int = 30) -> list[pd.DataFrame]:
        return [
            self.frame.iloc[start : start + size]
            for start in range(0, len(self.frame), size)
        ]

    def test_transform_with_report_records_batch_rows(self) -> None:
        _, report = self.cleaner.transform_with_report(self.frame)
        self.assertEqual(report.rows, len(self.frame))

    def test_transform_chunks_yields_independent_chunk_reports(self) -> None:
        chunks = self._chunks()
        before = self.cleaner.drift_report_

        results = list(self.cleaner.transform_chunks(chunks))

        self.assertEqual(len(results), len(chunks))
        self.assertIs(self.cleaner.drift_report_, before)
        for chunk, (cleaned, report) in zip(chunks, results, strict=True):
            expected, expected_report = self.cleaner.transform_with_report(chunk)
            pd.testing.assert_frame_equal(cleaned, expected)
            self.assertEqual(report.rows, len(chunk))
            pd.testing.assert_frame_equal(report.findings, expected_report.findings)

    def test_transform_chunks_rejects_a_bare_frame(self) -> None:
        with self.assertRaises(TypeError):
            list(self.cleaner.transform_chunks(self.frame))

    def test_transform_chunks_does_not_mutate_input_chunks(self) -> None:
        chunks = self._chunks()
        before = [chunk.copy(deep=True) for chunk in chunks]

        results = list(self.cleaner.transform_chunks(chunks))

        for chunk, original in zip(chunks, before, strict=True):
            pd.testing.assert_frame_equal(chunk, original)
        cleaned = pd.concat([frame for frame, _ in results])
        self.assertEqual(len(cleaned), len(self.frame))

    def test_combine_drift_reports_aggregates_rows_and_findings(self) -> None:
        reports = [
            report for _, report in self.cleaner.transform_chunks(self._chunks())
        ]

        combined = combine_drift_reports(reports)

        self.assertIsInstance(combined, TransformReport)
        self.assertEqual(combined.rows, len(self.frame))
        self.assertEqual(combined.chunks, len(reports))
        self.assertEqual(
            len(combined.findings),
            sum(len(report.findings) for report in reports),
        )
        self.assertEqual(
            combined.has_drift, any(report.has_drift for report in reports)
        )

    def test_combine_drift_reports_flags_errors_from_any_chunk(self) -> None:
        clean = self.cleaner.transform_with_report(self.frame)[1]
        drift = DriftReport(
            pd.DataFrame(
                [
                    {
                        "column": "Salary",
                        "check": "dtype",
                        "severity": "error",
                        "expected": "float64",
                        "actual": "object",
                        "message": "unexpected dtype",
                    }
                ]
            ),
            rows=5,
        )

        combined = combine_drift_reports([clean, drift])

        self.assertTrue(combined.has_errors)
        self.assertEqual(combined.rows, len(self.frame) + 5)
        self.assertEqual(combined.chunks, 2)
        with self.assertRaises(ValueError):
            combined.raise_if_errors()

    def test_combine_drift_reports_handles_an_empty_run(self) -> None:
        combined = combine_drift_reports([])
        self.assertEqual(combined.rows, 0)
        self.assertEqual(combined.chunks, 0)
        self.assertFalse(combined.has_drift)
        self.assertTrue(combined.to_dict()["findings"] == [])

    def test_combined_report_matches_single_transform_findings(self) -> None:
        chunked = combine_drift_reports(
            report for _, report in self.cleaner.transform_chunks(self._chunks())
        )
        single = self.cleaner.transform_with_report(self.frame)[1]

        self.assertEqual(len(chunked.findings), len(single.findings))
        self.assertEqual(set(chunked.findings["check"]), set(single.findings["check"]))


if __name__ == "__main__":
    unittest.main()
