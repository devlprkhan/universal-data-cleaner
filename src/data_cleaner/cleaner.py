"""The leak-safe :class:`DataCleaner` transformer."""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from pandas.api import types as ptypes
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.utils.validation import check_is_fitted

from ._logging import log_event
from ._roles import _series_kind, _stringify_identifier
from ._version import _ARTIFACT_VERSION, __version__
from .artifacts import (
    _artifact_integrity,
    _verify_artifact_integrity,
    fingerprint_dataframe,
    package_versions,
)
from .config import CleanerConfig
from .contract import DataContract, DriftReport
from .decisions import DECISION_COLUMNS, CleaningDecision
from .errors import ArtifactCompatibilityError, ArtifactIntegrityError

LOGGER = logging.getLogger(__name__)

#: Magnitude above which ``float64`` cannot represent every integer exactly.
_MAX_EXACT_FLOAT_INT = 2**53

#: Runtime dependencies whose major version is checked when loading an artifact.
_TRACKED_ENVIRONMENT = ("pandas", "numpy", "scikit_learn")


def _major_version(version: object) -> int | None:
    """Return the major component of a version string, or ``None``."""
    try:
        return int(str(version).split(".", 1)[0])
    except (TypeError, ValueError):
        return None


class DataCleaner(TransformerMixin, BaseEstimator):
    """Fit/transform data cleaner that prevents train/test leakage.

    The cleaner learns imputers, outlier bounds, category policies and schema
    information on training data, then applies exactly those learned rules to
    validation, test, or inference batches.
    """

    def __init__(self, config: CleanerConfig | None = None) -> None:
        self.config = config if config is not None else CleanerConfig()

    def fit(self, X: pd.DataFrame, y: object | None = None) -> DataCleaner:
        """Learn cleaning rules from training data."""
        frame = self._validate_frame(X, required=None, allow_empty=False)
        self._validate_training_contract(frame)
        self.decisions_: list[CleaningDecision] = []
        self.contract_ = self._resolve_contract(frame)
        self._record_contract_decision()
        frame = self._drop_ignored_columns(frame)
        roles = self._infer_roles(frame)
        self._validate_outlier_columns(roles)
        self.id_columns_ = [
            column for column in frame.columns if self._role_for(column) == "id"
        ]
        self.text_columns_ = [
            column for column in frame.columns if self._role_for(column) == "text"
        ]
        for column in self.id_columns_:
            self._record(
                column,
                "stringify_identifier",
                "identifier columns are treated as text",
                "contract",
                str(frame[column].dtype),
                "string",
            )
        prepared, missing_flags, generated = self._prepare_frame(frame, roles)
        self._record_type_decisions(frame, roles, generated)

        self.feature_names_in_ = np.asarray(list(frame.columns), dtype=object)
        self.n_features_in_ = len(frame.columns)
        self.input_schema_ = [
            {
                "name": column,
                "dtype": str(frame[column].dtype),
                "kind": _series_kind(frame[column]),
            }
            for column in frame.columns
        ]
        self.training_fingerprint_ = (
            fingerprint_dataframe(frame) if self.config.fingerprint_on_fit else None
        )
        self.roles_ = roles
        self.drift_report_ = DriftReport.empty().findings
        self.datetime_feature_columns_ = generated
        self.missing_counts_ = {
            column: int(flags.sum()) for column, flags in missing_flags.items()
        }

        self.numeric_columns_ = [
            column
            for column, role in roles.items()
            if role == "numeric" and column in prepared.columns
        ] + [column for columns in generated.values() for column in columns]
        self.calendar_columns_ = [
            column for columns in generated.values() for column in columns
        ]
        self.boolean_columns_ = [
            column for column, role in roles.items() if role == "boolean"
        ]
        self.categorical_columns_ = [
            column for column, role in roles.items() if role == "categorical"
        ]

        self.fill_values_: dict[str, Any] = {}
        self.outlier_bounds_: dict[str, tuple[float, float]] = {}
        self.outlier_counts_: dict[str, int] = {}
        self.outlier_quartiles_: dict[str, tuple[float, float]] = {}
        self.known_categories_: dict[str, frozenset | None] = {}
        self.numeric_dtypes_: dict[str, str] = {}

        self._fit_numeric(prepared, roles)
        self._fit_boolean(prepared)
        self._fit_categorical(prepared)
        if self.config.unseen_category == "fill" and self.categorical_columns_:
            self._record(
                "*",
                "unseen_category_policy",
                "unseen labels are replaced at transform time",
                "config",
                None,
                self.config.categorical_fill_value,
            )

        self.indicator_columns_: dict[str, str] = {}
        if self.config.add_missing_indicators:
            used = set(prepared.columns)
            for source, flags in missing_flags.items():
                if not bool(flags.any()):
                    continue
                base = f"{source}__is_missing"
                name = base
                suffix = 2
                while name in used:
                    name = f"{base}_{suffix}"
                    suffix += 1
                prepared[name] = flags.astype(bool)
                used.add(name)
                self.indicator_columns_[source] = name
                self._record(
                    source,
                    "add_missing_indicator",
                    "column had missing values during fit",
                    "config",
                    self.missing_counts_.get(source, 0),
                    name,
                )

        self.constant_columns_ = [
            column
            for column in prepared.columns
            if prepared[column].nunique(dropna=False) <= 1
        ]
        if self.config.drop_constant_columns:
            for column in self.constant_columns_:
                self._record(
                    column,
                    "drop_column",
                    "column is constant after cleaning",
                    "learned",
                    str(prepared[column].dtype),
                    None,
                )
        dropped = (
            set(self.constant_columns_) if self.config.drop_constant_columns else set()
        )
        output_order: list[str] = []
        for source in frame.columns:
            if roles[source] == "datetime":
                output_order.extend(generated[source])
            else:
                output_order.append(source)
        output_order.extend(self.indicator_columns_.values())
        self.columns_ = [
            column
            for column in output_order
            if column in prepared.columns and column not in dropped
        ]
        self.dropped_columns_ = sorted(
            set(frame.columns).difference(self.columns_).intersection(roles)
        )
        self._record(
            "*",
            "finalize_schema",
            "output schema assembled after cleaning",
            "inferred",
            int(self.n_features_in_),
            list(self.columns_),
        )

        self._build_summary()
        self.n_samples_fit_ = len(frame)
        self.fitted_at_ = datetime.now(timezone.utc).isoformat()
        if self.config.verbose:
            log_event(
                LOGGER,
                logging.INFO,
                "cleaner.fitted",
                (
                    f"DataCleaner fitted on {len(frame)} rows, "
                    f"{len(self.feature_names_in_)} input columns, "
                    f"{len(self.columns_)} output columns"
                ),
                rows=len(frame),
                input_columns=len(self.feature_names_in_),
                output_columns=len(self.columns_),
            )
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        """Apply learned cleaning rules without fitting anything.

        The findings for this batch are also stored on the instance and can be
        read with :meth:`drift_report`. That attribute is per-instance
        last-transform state, so concurrent calls can overwrite it. Use
        :meth:`transform_with_report` when you need the report that belongs to
        exactly one batch.
        """
        cleaned, report = self._transform(X)
        self.drift_report_ = report.findings
        return cleaned

    def transform_with_report(
        self, X: pd.DataFrame
    ) -> tuple[pd.DataFrame, DriftReport]:
        """Clean ``X`` and return the frame together with its drift report.

        Unlike :meth:`transform`, this method does not read or write the shared
        ``drift_report_`` state, so it is safe to call concurrently on one
        fitted cleaner from multiple threads or batch workers.

        Parameters
        ----------
        X:
            Inference batch. It is never mutated and no rows are dropped.

        Returns
        -------
        tuple[pandas.DataFrame, DriftReport]
            The cleaned frame and the contract findings for this batch.
        """
        return self._transform(X)

    def transform_chunks(
        self, chunks: Iterable[pd.DataFrame]
    ) -> Iterator[tuple[pd.DataFrame, DriftReport]]:
        """Clean a stream of frames and yield each result with its own report.

        This is the chunked counterpart to :meth:`transform_with_report`. It
        keeps one chunk in memory at a time, never writes shared instance state,
        and is safe to consume from concurrent workers as long as each worker
        owns its iterator.

        Parameters
        ----------
        chunks:
            Iterable of DataFrames, usually produced by
            :func:`~data_cleaner.iter_csv_safe` or
            :func:`~data_cleaner.iter_parquet_safe`. A bare DataFrame is rejected
            because iterating it would yield column names, not batches.

        Yields
        ------
        tuple[pandas.DataFrame, DriftReport]
            The cleaned chunk and its findings. ``report.rows`` is the chunk
            size. Use :func:`~data_cleaner.combine_drift_reports` to roll the
            reports up without keeping every frame.

        Examples
        --------
        >>> cleans = cleaner.transform_chunks(frame for frame, _ in chunks)
        >>> for cleaned, report in cleans:
        ...     store(cleaned)
        """
        # Typed as ``object`` so the guard stays reachable for static checkers:
        # the annotation promises an iterable, but a bare frame is a likely
        # mistake and must fail with a clear message instead of yielding columns.
        raw: object = chunks
        if isinstance(raw, pd.DataFrame):
            raise TypeError(
                "chunks must be an iterable of DataFrames, not a single "
                "DataFrame; use transform_with_report() for one frame or wrap "
                "it in a list"
            )
        for chunk in chunks:
            yield self.transform_with_report(chunk)

    def _transform(self, X: pd.DataFrame) -> tuple[pd.DataFrame, DriftReport]:
        """Shared implementation for the public transform entry points."""
        self._ensure_fitted()
        frame = self._validate_frame(X, required=None, allow_empty=True)
        report = self._contract_report(frame)
        missing = [
            column for column in self.feature_names_in_ if column not in frame.columns
        ]
        if missing:
            raise ValueError(
                "DataFrame is missing required columns: "
                f"{missing}. Missing fitted input columns are always fatal, "
                "regardless of on_drift, because the cleaner cannot safely "
                "reconstruct them. Fit on the training schema and provide every "
                f"fitted column.\nDrift details:\n{report.summary()}"
            )
        self._handle_drift(report)
        expected = list(self.feature_names_in_)
        extra = [column for column in frame.columns if column not in expected]
        if extra:
            log_event(
                LOGGER,
                logging.WARNING,
                "transform.unexpected_columns",
                (
                    f"Ignoring {len(extra)} unexpected column(s) at transform "
                    f"time: {extra}"
                ),
                columns=extra,
            )
        if list(frame.columns) != expected:
            frame = frame.loc[:, expected]
        prepared, missing_flags, _ = self._prepare_frame(frame, self.roles_)

        for column in self.numeric_columns_:
            prepared[column] = self._clean_numeric(column, prepared[column])

        for column in self.boolean_columns_:
            boolean_series = prepared[column].astype("boolean")
            prepared[column] = boolean_series.fillna(self.fill_values_[column]).astype(
                bool
            )

        for column in self.categorical_columns_:
            categorical_series = prepared[column].astype(object)
            fill = self.fill_values_[column]
            protected = column in self.id_columns_ or column in self.text_columns_
            if self.config.unseen_category == "fill" and not protected:
                known = self.known_categories_.get(column)
                if known is not None:
                    unseen = categorical_series.notna() & ~categorical_series.isin(
                        known
                    )
                    categorical_series = categorical_series.mask(
                        unseen, self.config.categorical_fill_value
                    )
            prepared[column] = categorical_series.fillna(fill).astype(object)

        for source, indicator in self.indicator_columns_.items():
            prepared[indicator] = missing_flags[source].astype(bool)

        if self.config.drop_constant_columns and self.constant_columns_:
            prepared = prepared.drop(
                columns=[c for c in self.constant_columns_ if c in prepared.columns]
            )

        missing_output = [c for c in self.columns_ if c not in prepared.columns]
        if missing_output:
            raise RuntimeError(
                f"Internal error: expected cleaned columns missing: {missing_output}"
            )
        if list(prepared.columns) == list(self.columns_):
            return prepared, report
        return prepared.reindex(columns=self.columns_), report

    def fit_transform(self, X: pd.DataFrame, y: object | None = None) -> pd.DataFrame:
        """Fit on ``X`` and return the cleaned training DataFrame."""
        return self.fit(X, y).transform(X)

    def get_feature_names_out(
        self, input_features: list[str] | None = None
    ) -> np.ndarray:
        """Return cleaned output column names."""
        self._ensure_fitted()
        if input_features is not None and list(input_features) != list(
            self.feature_names_in_
        ):
            raise ValueError("input_features must match the columns seen during fit")
        return np.asarray(self.columns_, dtype=object)

    def cleaning_summary(self) -> pd.DataFrame:
        """Return a learned cleaning summary for auditing/debugging."""
        self._ensure_fitted()
        return self.cleaning_summary_.copy()

    def outlier_summary(self) -> pd.DataFrame:
        """Return outlier bounds learned for numeric columns."""
        self._ensure_fitted()
        rows = []
        for column in self.numeric_columns_:
            lower, upper = self.outlier_bounds_[column]
            q1, q3 = self.outlier_quartiles_.get(column, (np.nan, np.nan))
            rows.append(
                {
                    "column": column,
                    "q1": q1,
                    "q3": q3,
                    "lower_bound": lower,
                    "upper_bound": upper,
                    "outliers_capped": self.outlier_counts_.get(column, 0),
                    "method": "iqr"
                    if np.isfinite(lower) or np.isfinite(upper)
                    else "disabled",
                }
            )
        return pd.DataFrame(rows)

    def drift_report(self) -> pd.DataFrame:
        """Return the column-contract drift findings seen at the last ``transform``."""
        self._ensure_fitted()
        return self.drift_report_.copy()

    def fitted_contract(self) -> DataContract | None:
        """Return the contract used by this fitted cleaner."""
        self._ensure_fitted()
        return self.contract_

    def decision_log(self) -> pd.DataFrame:
        """Return one row per learned or configured cleaning decision."""
        self._ensure_fitted()
        decisions = getattr(self, "decisions_", [])
        return pd.DataFrame(
            [decision.to_dict() for decision in decisions],
            columns=DECISION_COLUMNS,
        )

    def fingerprint(self, X: pd.DataFrame) -> str:
        """Return a stable schema + statistics fingerprint for ``X``."""
        self._ensure_fitted()
        frame = self._validate_frame(X, required=None, allow_empty=True)
        return fingerprint_dataframe(frame)

    def to_manifest(
        self,
        X: pd.DataFrame | None = None,
        *,
        include_fingerprint: bool = False,
    ) -> dict[str, object]:
        """Return a JSON-serializable manifest describing this fitted cleaner.

        Parameters
        ----------
        X:
            Optional frame to fingerprint. When omitted and
            ``include_fingerprint`` is true, the fingerprint computed during fit
            is used (requires ``CleanerConfig(fingerprint_on_fit=True)``).
        include_fingerprint:
            Include a :func:`fingerprint_dataframe` hash in the manifest.

        Raises
        ------
        ValueError
            If a fingerprint is requested but none can be computed.
        """
        self._ensure_fitted()
        fingerprint: str | None = None
        if include_fingerprint:
            if X is not None:
                fingerprint = self.fingerprint(X)
            elif getattr(self, "training_fingerprint_", None) is not None:
                fingerprint = self.training_fingerprint_
            else:
                raise ValueError(
                    "No fingerprint available. Pass X=... or fit with "
                    "CleanerConfig(fingerprint_on_fit=True)."
                )

        contract = self.contract_
        return {
            "library_version": __version__,
            "artifact_version": _ARTIFACT_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "environment": package_versions(),
            "config": asdict(self.config),
            "contract": None if contract is None else contract.to_dict(),
            "input_schema": [dict(item) for item in getattr(self, "input_schema_", [])],
            "output_columns": list(self.columns_),
            "fitted": {
                "n_samples": int(self.n_samples_fit_),
                "n_features_in": int(self.n_features_in_),
                "n_features_out": len(self.columns_),
                "fitted_at": self.fitted_at_,
            },
            "decisions": [
                decision.to_dict() for decision in getattr(self, "decisions_", [])
            ],
            "fingerprint": fingerprint,
        }

    def artifact_manifest(
        self,
        X: pd.DataFrame | None = None,
        *,
        include_fingerprint: bool = False,
    ) -> dict[str, object]:
        """Return the manifest stored in the artifact, or build a fresh one.

        After :meth:`load`, this returns the manifest captured when the
        artifact was saved. For a fitted-but-unsaved cleaner it falls back to
        :meth:`to_manifest`.
        """
        self._ensure_fitted()
        stored = getattr(self, "artifact_manifest_", None)
        if stored is not None:
            return deepcopy(stored)
        return self.to_manifest(X, include_fingerprint=include_fingerprint)

    def _validate_training_contract(self, frame: pd.DataFrame) -> None:
        """Fail fast when a required explicit-contract column is absent."""
        contract = self.config.contract
        if contract is None:
            return
        missing = [
            spec.name
            for spec in contract.columns
            if spec.required
            and spec.role != "ignore"
            and spec.name not in frame.columns
        ]
        if missing:
            raise ValueError(
                "Training data is missing required contract columns: "
                f"{missing}. Add them to the training frame or set "
                "required=False on the column spec."
            )

    def _validate_outlier_columns(self, roles: dict[str, str]) -> None:
        """Ensure explicit outlier columns resolve to numeric columns."""
        configured = self.config.outlier_columns
        if not configured:
            return
        invalid = [column for column in configured if roles.get(column) != "numeric"]
        if invalid:
            raise ValueError(f"outlier_columns must name numeric columns: {invalid}")

    def _resolve_contract(self, frame: pd.DataFrame) -> DataContract | None:
        if self.config.contract is not None:
            return self.config.contract
        if not self.config.infer_contract:
            return None
        return DataContract.infer_from(frame, config=self.config)

    def _drop_ignored_columns(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.contract_ is None:
            return frame
        ignored = [
            column
            for column in frame.columns
            if (
                (spec := self.contract_.spec_for(column)) is not None
                and spec.role == "ignore"
            )
        ]
        for column in ignored:
            self._record(
                column,
                "drop_column",
                "column role is 'ignore'",
                "contract",
                str(frame[column].dtype),
                None,
            )
        return frame.drop(columns=ignored) if ignored else frame

    def _role_for(self, column: str) -> str | None:
        if self.contract_ is None:
            return None
        spec = self.contract_.spec_for(column)
        return spec.role if spec is not None else None

    def _contract_report(self, frame: pd.DataFrame) -> DriftReport:
        report = (
            self.contract_.check(frame)
            if self.contract_ is not None
            else DriftReport.empty()
        )
        report.rows = len(frame)
        return report

    def _handle_drift(self, report: DriftReport) -> None:
        if not report.has_drift:
            return
        if self.config.on_drift == "raise" and report.has_errors:
            raise ValueError(f"Schema drift detected:\n{report.summary()}")
        if self.config.on_drift in {"raise", "warn"}:
            log_event(
                LOGGER,
                logging.WARNING,
                "contract.drift_detected",
                f"Schema drift detected:\n{report.summary()}",
                findings=len(report.findings),
                has_errors=report.has_errors,
            )

    def save(self, path: str | Path) -> Path:
        """Persist the fitted cleaner and its manifest as a joblib artifact.

        The artifact is written to a temporary file in the destination
        directory, read back to validate it, and then atomically moved into
        place with :func:`os.replace`. An interrupted or failed save never
        leaves a truncated artifact at ``path``, and partial files are removed.
        """
        self._ensure_fitted()
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        created_at = datetime.now(timezone.utc).isoformat()
        has_fingerprint = getattr(self, "training_fingerprint_", None) is not None
        manifest = self.to_manifest(include_fingerprint=has_fingerprint)
        manifest["created_at"] = created_at
        manifest["integrity"] = _artifact_integrity(manifest)
        payload = {
            "artifact_version": _ARTIFACT_VERSION,
            "library_version": __version__,
            "created_at": created_at,
            "manifest": manifest,
            "fingerprint": self.training_fingerprint_,
            "cleaner": self,
        }

        handle, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
        )
        os.close(handle)
        temporary = Path(temporary_name)
        try:
            joblib.dump(payload, temporary, compress=3)
            written = joblib.load(temporary)
            if not isinstance(written, dict) or "cleaner" not in written:
                raise ValueError("Written artifact failed validation")
            os.replace(temporary, target)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return target

    @classmethod
    def load(
        cls,
        path: str | Path,
        verify_version: bool = True,
        *,
        allow_incompatible: bool = False,
        strict_environment: bool = False,
        verify_integrity: bool = True,
    ) -> DataCleaner:
        """Load a saved cleaner artifact and restore its manifest.

        Artifacts written by a different artifact format version or a different
        library major version are refused by default. Pass
        ``allow_incompatible=True`` to load them with a warning, or
        ``verify_version=False`` to skip the compatibility check entirely.
        ``joblib.load`` uses pickle, so only load artifacts you trust.

        The manifest carries a SHA-256 digest over its own canonical JSON. When
        present, it is verified by default and a mismatch raises
        :class:`ArtifactIntegrityError`. Pass ``verify_integrity=False`` to skip
        the check; artifacts saved before this feature log a warning instead.

        The manifest records the pandas, NumPy, and scikit-learn versions used
        when the artifact was written. A major-version mismatch logs a warning
        by default; pass ``strict_environment=True`` to raise
        :class:`ArtifactCompatibilityError` instead.
        """
        try:
            payload = joblib.load(Path(path))
        except Exception as exc:
            raise ValueError(f"Artifact could not be read: {exc}") from exc
        if not isinstance(payload, dict) or "cleaner" not in payload:
            raise ValueError("File is not a valid DataCleaner artifact")
        cleaner = payload["cleaner"]
        if not isinstance(cleaner, cls):
            raise TypeError("Artifact does not contain a DataCleaner")

        artifact_version = payload.get("artifact_version")
        library_version = payload.get("library_version")

        incompatible: list[str] = []
        if artifact_version is None:
            incompatible.append("Artifact format version is missing")
        elif artifact_version != _ARTIFACT_VERSION:
            incompatible.append(
                f"Artifact version {artifact_version} is not the current "
                f"version {_ARTIFACT_VERSION}"
            )
        if library_version is None:
            incompatible.append("Artifact library version is missing")
        elif _major_version(library_version) != _major_version(__version__):
            incompatible.append(
                f"Artifact was created with library {library_version}; the "
                f"current version is {__version__}"
            )

        if verify_version and incompatible:
            reason = "; ".join(incompatible)
            if not allow_incompatible:
                raise ArtifactCompatibilityError(
                    f"Cannot load incompatible artifact: {reason}. Retrain and "
                    "save with the current version, or pass "
                    "allow_incompatible=True only if you accept the risk."
                )
            log_event(
                LOGGER,
                logging.WARNING,
                "artifact.incompatible_loaded",
                f"Loading incompatible artifact because "
                f"allow_incompatible=True: {reason}",
                reason=reason,
            )
        elif (
            verify_version
            and library_version is not None
            and library_version != __version__
        ):
            log_event(
                LOGGER,
                logging.WARNING,
                "artifact.version_warning",
                (
                    f"Artifact was created with library version "
                    f"{library_version}, current version is {__version__}"
                ),
                artifact_version=library_version,
                current_version=__version__,
            )

        manifest = payload.get("manifest")
        if not isinstance(manifest, dict):
            log_event(
                LOGGER,
                logging.WARNING,
                "artifact.manifest_missing",
                "Artifact has no manifest; it was created by an older version",
            )
            manifest = None
        elif verify_integrity:
            if "integrity" in manifest:
                if not _verify_artifact_integrity(manifest):
                    raise ArtifactIntegrityError(
                        "Artifact manifest failed integrity verification. The "
                        "stored digest does not match the manifest content; the "
                        "file may have been modified or corrupted. Retrain and "
                        "save it again, or pass verify_integrity=False only if "
                        "you accept the risk."
                    )
            else:
                log_event(
                    LOGGER,
                    logging.WARNING,
                    "artifact.integrity_missing",
                    (
                        "Artifact has no integrity record; it was created by an "
                        "older version"
                    ),
                )
        cleaner.artifact_manifest_ = manifest

        if verify_version and manifest is not None:
            cls._check_environment(manifest, strict=strict_environment)

        if not hasattr(cleaner, "decisions_"):
            log_event(
                LOGGER,
                logging.WARNING,
                "artifact.decisions_missing",
                "Artifact has no decision log; decision_log() will be empty",
            )
            cleaner.decisions_ = []
        if not hasattr(cleaner, "input_schema_"):
            cleaner.input_schema_ = (
                list(manifest.get("input_schema", [])) if manifest else []
            )
        if not hasattr(cleaner, "training_fingerprint_"):
            cleaner.training_fingerprint_ = payload.get("fingerprint")
        return cleaner

    @staticmethod
    def _check_environment(manifest: dict[str, object], *, strict: bool) -> None:
        """Warn or fail when recorded runtime majors differ from the current ones."""
        environment = manifest.get("environment")
        if not isinstance(environment, dict):
            return
        current = package_versions()
        mismatches = []
        for name in _TRACKED_ENVIRONMENT:
            recorded = environment.get(name)
            if recorded is None:
                continue
            if _major_version(recorded) != _major_version(current.get(name)):
                mismatches.append(f"{name} {recorded} (current {current.get(name)})")
        if not mismatches:
            return
        message = (
            "Artifact was created with a different runtime environment: "
            + "; ".join(mismatches)
        )
        if strict:
            raise ArtifactCompatibilityError(
                f"{message}. Retrain and save with the current environment, or "
                "pass strict_environment=False to load it with a warning."
            )
        log_event(
            LOGGER,
            logging.WARNING,
            "artifact.environment_mismatch",
            message,
            mismatches=mismatches,
        )

    def _ensure_fitted(self) -> None:
        check_is_fitted(self, attributes=["columns_"])

    def _record(
        self,
        column: str,
        action: str,
        reason: str,
        source: str,
        before: object = None,
        after: object = None,
    ) -> None:
        self.decisions_.append(
            CleaningDecision(
                column=column,
                action=action,
                reason=reason,
                source=source,
                before=before,
                after=after,
            )
        )

    def _record_contract_decision(self) -> None:
        if self.config.contract is not None:
            self._record(
                "*",
                "use_contract",
                "explicit column contract supplied in config",
                "contract",
                None,
                len(self.config.contract.columns),
            )
        elif self.contract_ is not None:
            self._record(
                "*",
                "infer_contract",
                "conservative contract inferred from the training schema",
                "default",
                None,
                len(self.contract_.columns),
            )

    def _role_source(self, column: str) -> str:
        if self.config.contract is not None and self._role_for(column) is not None:
            return "contract"
        cfg = self.config
        if (
            column in cfg.numeric_columns
            or column in cfg.categorical_columns
            or column in cfg.datetime_columns
        ):
            return "config"
        return "inferred"

    def _record_type_decisions(
        self,
        frame: pd.DataFrame,
        roles: dict[str, str],
        generated: dict[str, list[str]],
    ) -> None:
        for column, role in roles.items():
            source = self._role_source(column)
            original = str(frame[column].dtype)
            if role == "datetime":
                self._record(
                    column,
                    "expand_datetime",
                    "datetime column expanded into calendar features",
                    source,
                    original,
                    generated.get(column, []),
                )
            elif role == "numeric" and not ptypes.is_numeric_dtype(frame[column]):
                self._record(
                    column,
                    "coerce_numeric",
                    "parsed non-numeric input as float",
                    source,
                    original,
                    "float64",
                )
            elif role == "boolean" and not ptypes.is_bool_dtype(frame[column]):
                self._record(
                    column,
                    "coerce_boolean",
                    "cast input to boolean",
                    source,
                    original,
                    "bool",
                )

    def _validate_frame(
        self,
        frame: pd.DataFrame,
        *,
        required: list[str] | None,
        allow_empty: bool,
    ) -> pd.DataFrame:
        if not isinstance(frame, pd.DataFrame):
            raise TypeError("X must be a pandas DataFrame")
        non_string = [column for column in frame.columns if not isinstance(column, str)]
        if non_string:
            raise TypeError(
                "DataCleaner requires string column names; got "
                f"{non_string!r}. Rename the columns before fitting."
            )
        if frame.columns.has_duplicates:
            duplicates = frame.columns[frame.columns.duplicated()].tolist()
            raise ValueError(f"Duplicate column names are not allowed: {duplicates}")
        if required:
            missing = [column for column in required if column not in frame.columns]
            if missing:
                raise ValueError(
                    "DataFrame is missing required columns: "
                    f"{missing}. Fit the cleaner on the training schema first."
                )
        if not allow_empty and frame.empty:
            raise ValueError("Cannot fit DataCleaner on an empty DataFrame")
        # The cleaner never mutates the caller's frame: every cleaning step
        # builds a new Series or DataFrame. Returning the input avoids a full
        # copy of large batches; the no-mutation guarantee is covered by tests.
        return frame

    def _infer_roles(self, frame: pd.DataFrame) -> dict[str, str]:
        cfg = self.config
        configured = (
            list(cfg.numeric_columns)
            + list(cfg.categorical_columns)
            + list(cfg.datetime_columns)
        )
        missing = [column for column in configured if column not in frame.columns]
        if missing:
            raise ValueError(f"Configured columns not found in DataFrame: {missing}")

        roles: dict[str, str] = {}
        for column in frame.columns:
            hint = self._role_for(column)
            if hint == "ignore":
                roles[column] = "ignore"
                continue
            if hint == "numeric":
                roles[column] = "numeric"
                continue
            if hint in {"category", "id", "text"}:
                roles[column] = "categorical"
                continue
            if hint == "boolean":
                roles[column] = "boolean"
                continue
            if hint == "datetime":
                roles[column] = "datetime"
                continue
            if column in cfg.datetime_columns:
                roles[column] = "datetime"
            elif column in cfg.numeric_columns:
                roles[column] = "numeric"
            elif column in cfg.categorical_columns:
                roles[column] = "categorical"
            elif ptypes.is_bool_dtype(frame[column]):
                roles[column] = "boolean"
            elif ptypes.is_datetime64_any_dtype(frame[column]):
                raise ValueError(
                    f"Column '{column}' is datetime-like but is not configured. "
                    "Add it to CleanerConfig.datetime_columns."
                )
            elif ptypes.is_complex_dtype(frame[column]):
                raise TypeError(f"Column '{column}' has unsupported complex dtype")
            elif ptypes.is_numeric_dtype(frame[column]):
                roles[column] = "numeric"
            else:
                roles[column] = "categorical"
        return roles

    def _parse_datetime(self, series: pd.Series) -> pd.Series:
        try:
            parsed = pd.to_datetime(series, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None and pd.api.types.is_datetime64_any_dtype(parsed.dtype):
            return parsed
        # A column can mix offsets (for example ``+00:00`` and ``+05:00``).
        # Some pandas versions return an object-dtype Series for that case
        # while others raise, so the dtype check above is required. There is
        # no single local wall clock for such a column, so fall back to UTC
        # rather than failing the whole fit/transform.
        try:
            return pd.to_datetime(series, errors="coerce", utc=True)
        except (TypeError, ValueError):
            return pd.to_datetime(series, errors="coerce", format="mixed", utc=True)

    @staticmethod
    def _coerce_numeric(series: pd.Series) -> pd.Series:
        numeric = pd.to_numeric(series, errors="coerce")
        if ptypes.is_integer_dtype(numeric):
            return numeric
        numeric = numeric.astype("float64")
        return numeric.replace([np.inf, -np.inf], np.nan)

    @staticmethod
    def _lossy_integer_count(series: pd.Series) -> int:
        """Count integral values that ``float64`` cannot represent exactly."""
        numeric = pd.to_numeric(series, errors="coerce").dropna()
        if numeric.empty:
            return 0
        values = numeric.to_numpy()
        if ptypes.is_integer_dtype(numeric):
            candidates = values[np.abs(values.astype("float64")) > _MAX_EXACT_FLOAT_INT]
            return sum(
                1 for item in candidates.tolist() if int(float(item)) != int(item)
            )
        if not ptypes.is_float_dtype(numeric):
            return 0
        integral = np.mod(values, 1) == 0
        beyond = np.abs(values) > _MAX_EXACT_FLOAT_INT
        return int((integral & beyond).sum())

    @staticmethod
    def _fits_signed_int64(series: pd.Series) -> bool:
        """Return whether an integer series can be held in a nullable ``Int64``."""
        if ptypes.is_unsigned_integer_dtype(series):
            valid = series.dropna()
            return valid.empty or int(valid.max()) <= np.iinfo(np.int64).max
        return True

    @staticmethod
    def _as_integer_series(series: pd.Series) -> pd.Series | None:
        """Return an exact nullable-integer view of ``series`` when possible."""
        numeric = pd.to_numeric(series, errors="coerce")
        if ptypes.is_integer_dtype(numeric):
            if not DataCleaner._fits_signed_int64(numeric):
                return None
            return numeric.astype("Int64")
        if not ptypes.is_float_dtype(numeric):
            return None
        valid = numeric.dropna()
        if valid.empty:
            return numeric.astype("Int64")
        values = valid.to_numpy()
        if not bool((np.mod(values, 1) == 0).all()):
            return None
        limit = float(np.iinfo(np.int64).max) + 1.0
        if bool((values >= limit).any()) or bool((values < -limit).any()):
            return None
        return numeric.astype("Int64")

    def _handle_precision_loss(self, column: str, count: int, *, at_fit: bool) -> None:
        """Apply the configured policy when a float conversion would be lossy."""
        if self.config.preserve_integer_dtypes:
            hint = (
                "Use integral imputation values and outlier bounds to keep "
                "them as integers"
            )
        else:
            hint = (
                "Set CleanerConfig(preserve_integer_dtypes=True) to keep them "
                "as integers"
            )
        message = (
            f"Column '{column}' has {count} integer value(s) that float64 "
            f"cannot represent exactly (magnitude above 2^53). {hint}, or use "
            "on_precision_loss='raise' to fail instead of continuing."
        )
        policy = self.config.on_precision_loss
        if policy == "raise":
            raise ValueError(message)
        if policy == "warn":
            log_event(
                LOGGER,
                logging.WARNING,
                "numeric.precision_loss",
                message,
                column=column,
                values=count,
            )
        if at_fit:
            self._record(
                column,
                "numeric_precision",
                "float64 conversion may lose precision for large integers",
                "learned",
                count,
                self.numeric_dtypes_.get(column),
            )

    def _clean_numeric(self, column: str, series: pd.Series) -> pd.Series:
        """Apply learned imputation and bounds, preserving integer dtype if safe."""
        fill = self.fill_values_[column]
        lower, upper = self.outlier_bounds_[column]
        if self.numeric_dtypes_.get(column) == "int64":
            integer = self._as_integer_series(series)
            if integer is not None and float(fill).is_integer():
                filled = integer.fillna(int(fill))
                if np.isfinite(lower):
                    filled = filled.clip(lower=int(lower))
                if np.isfinite(upper):
                    filled = filled.clip(upper=int(upper))
                return filled.astype("int64")
            log_event(
                LOGGER,
                logging.WARNING,
                "numeric.integer_fallback",
                (
                    f"Column '{column}' was fitted as integer but contains "
                    "non-integral or out-of-range values; falling back to "
                    "float64 for this batch"
                ),
                column=column,
            )

        lossy = self._lossy_integer_count(series)
        if lossy:
            self._handle_precision_loss(column, lossy, at_fit=False)
        numeric = series.astype("float64")
        return numeric.fillna(fill).clip(lower=lower, upper=upper).astype("float64")

    @staticmethod
    def _as_float(values: pd.Series) -> pd.Series:
        return pd.to_numeric(values, errors="coerce").astype("float64")

    def _extract_datetime_features(
        self, parsed: pd.Series, source: str
    ) -> pd.DataFrame:
        features: dict[str, pd.Series] = {}
        for feature in self.config.datetime_features:
            if feature == "year":
                values = parsed.dt.year
            elif feature == "month":
                values = parsed.dt.month
            elif feature == "day":
                values = parsed.dt.day
            elif feature == "dayofweek":
                values = parsed.dt.dayofweek
            elif feature == "quarter":
                values = parsed.dt.quarter
            elif feature == "dayofyear":
                values = parsed.dt.dayofyear
            elif feature == "weekofyear":
                values = parsed.dt.isocalendar().week
            elif feature == "hour":
                values = parsed.dt.hour
            elif feature == "minute":
                values = parsed.dt.minute
            else:  # is_weekend
                day_of_week = parsed.dt.dayofweek
                values = pd.Series(np.nan, index=parsed.index, dtype="float64")
                valid = day_of_week.notna()
                values.loc[valid] = day_of_week.loc[valid].ge(5).astype(float)
            features[f"{source}__{feature}"] = self._as_float(values)
        return pd.DataFrame(features, index=parsed.index)

    def _prepare_frame(
        self, frame: pd.DataFrame, roles: dict[str, str]
    ) -> tuple[pd.DataFrame, dict[str, pd.Series], dict[str, list[str]]]:
        cfg = self.config
        prepared: dict[str, pd.Series] = {}
        missing_flags: dict[str, pd.Series] = {}
        generated: dict[str, list[str]] = {}

        reserved = set(frame.columns)
        for source in frame.columns:
            if roles[source] != "datetime":
                continue
            names = [f"{source}__{feature}" for feature in cfg.datetime_features]
            collisions = set(names) & reserved
            if collisions:
                raise ValueError(
                    f"Generated datetime feature names collide with existing columns: "
                    f"{sorted(collisions)}"
                )
            reserved.update(names)

        for source in frame.columns:
            role = roles[source]
            series = frame[source]
            if role == "datetime":
                parsed = self._parse_datetime(series)
                missing_flags[source] = parsed.isna()
                features = self._extract_datetime_features(parsed, source)
                generated[source] = list(features.columns)
                for name in features.columns:
                    prepared[name] = features[name]
            elif role == "numeric":
                numeric = self._coerce_numeric(series)
                missing_flags[source] = numeric.isna()
                prepared[source] = numeric
            elif role == "boolean":
                boolean = series.astype("boolean")
                missing_flags[source] = boolean.isna()
                prepared[source] = boolean
            else:
                categorical = series.astype(object)
                if source in self.id_columns_:
                    categorical = categorical.map(_stringify_identifier)
                missing_flags[source] = categorical.isna()
                prepared[source] = categorical

        return pd.DataFrame(prepared, index=frame.index), missing_flags, generated

    def _fit_numeric(self, prepared: pd.DataFrame, roles: dict[str, str]) -> None:
        cfg = self.config
        for column in self.numeric_columns_:
            source = prepared[column]
            numeric = pd.to_numeric(source, errors="coerce")
            valid = numeric.dropna()
            valid_float = valid.astype("float64") if not valid.empty else valid
            if cfg.numeric_imputation == "median":
                fill = (
                    valid_float.median() if not valid.empty else cfg.numeric_fill_value
                )
            elif cfg.numeric_imputation == "mean":
                fill = valid_float.mean() if not valid.empty else cfg.numeric_fill_value
            else:
                fill = cfg.numeric_fill_value

            try:
                fill = float(fill)
            except (TypeError, ValueError):
                fill = cfg.numeric_fill_value
            if not np.isfinite(fill):
                fill = cfg.numeric_fill_value

            if column in roles:
                missing = int(numeric.isna().sum())
                imputation_source = (
                    "config" if cfg.numeric_imputation == "constant" else "learned"
                )
                self._record(
                    column,
                    "impute",
                    f"{cfg.numeric_imputation} imputation for numeric values",
                    imputation_source,
                    missing,
                    fill,
                )

            lower, upper = -np.inf, np.inf
            q1 = q3 = np.nan
            outliers = 0
            iqr = 0.0
            selected = cfg.outlier_columns
            cap_enabled = column in selected if selected else cfg.cap_outliers
            should_cap = (
                cap_enabled and roles.get(column) == "numeric" and not valid.empty
            )
            if should_cap:
                q1 = float(valid_float.quantile(0.25))
                q3 = float(valid_float.quantile(0.75))
                iqr = q3 - q1
                if iqr > 0:
                    lower = q1 - cfg.outlier_multiplier * iqr
                    upper = q3 + cfg.outlier_multiplier * iqr
                    outliers = int(
                        ((valid_float < lower) | (valid_float > upper)).sum()
                    )
                    self._record(
                        column,
                        "cap_outliers",
                        f"IQR x {cfg.outlier_multiplier} bounds",
                        "learned",
                        outliers,
                        (lower, upper),
                    )
                else:
                    self._record(
                        column,
                        "skip_outliers",
                        "IQR is zero, so capping was skipped",
                        "learned",
                        0,
                        None,
                    )

            integral_bounds = (
                not np.isfinite(lower) or float(lower).is_integer()
            ) and (not np.isfinite(upper) or float(upper).is_integer())
            preserve = (
                cfg.preserve_integer_dtypes
                and ptypes.is_integer_dtype(numeric)
                and not valid.empty
                and float(fill).is_integer()
                and integral_bounds
                and self._fits_signed_int64(numeric)
            )
            if preserve:
                cleaned_int = numeric.astype("Int64").fillna(int(fill))
                if np.isfinite(lower):
                    cleaned_int = cleaned_int.clip(lower=int(lower))
                if np.isfinite(upper):
                    cleaned_int = cleaned_int.clip(upper=int(upper))
                self.numeric_dtypes_[column] = "int64"
                prepared[column] = cleaned_int.astype("int64")
            else:
                self.numeric_dtypes_[column] = "float64"
                lossy = self._lossy_integer_count(numeric)
                if lossy:
                    self._handle_precision_loss(column, lossy, at_fit=True)
                cleaned = numeric.astype("float64")
                cleaned = cleaned.fillna(fill).clip(lower=lower, upper=upper)
                prepared[column] = cleaned.astype("float64")
            self.fill_values_[column] = fill
            self.outlier_bounds_[column] = (lower, upper)
            self.outlier_counts_[column] = outliers
            self.outlier_quartiles_[column] = (q1, q3)

    def _fit_boolean(self, prepared: pd.DataFrame) -> None:
        for column in self.boolean_columns_:
            series = prepared[column].astype("boolean")
            valid = series.dropna()
            fill = bool(valid.mode().iloc[0]) if not valid.empty else False
            self._record(
                column,
                "impute",
                "boolean mode learned from training data",
                "learned",
                int(series.isna().sum()),
                fill,
            )
            prepared[column] = series.fillna(fill).astype(bool)
            self.fill_values_[column] = fill

    def _fit_categorical(self, prepared: pd.DataFrame) -> None:
        cfg = self.config
        for column in self.categorical_columns_:
            series = prepared[column].astype(object)
            valid = series.dropna()
            protected = column in self.id_columns_ or column in self.text_columns_
            if cfg.categorical_imputation == "mode" and not protected:
                modes = valid.mode(dropna=True)
                fill = modes.iloc[0] if not modes.empty else cfg.categorical_fill_value
            else:
                fill = cfg.categorical_fill_value

            if protected:
                reason = "id/text columns use the placeholder instead of a statistic"
                source = "contract"
            elif cfg.categorical_imputation == "mode":
                reason = "categorical mode learned from training data"
                source = "learned"
            else:
                reason = "configured categorical fill value"
                source = "config"
            self._record(
                column,
                "impute",
                reason,
                source,
                int(series.isna().sum()),
                fill,
            )
            prepared[column] = series.fillna(fill).astype(object)
            self.fill_values_[column] = fill
            if cfg.unseen_category == "fill":
                try:
                    self.known_categories_[column] = frozenset(valid.unique())
                except TypeError:
                    self.known_categories_[column] = None
            else:
                self.known_categories_[column] = None

    def _build_summary(self) -> None:
        rows: list[dict[str, object]] = []
        for source, role in self.roles_.items():
            if role == "datetime":
                rows.append(
                    {
                        "column": source,
                        "kind": "datetime",
                        "missing_in_fit": self.missing_counts_.get(source, 0),
                        "fill_value": "",
                        "lower_bound": np.nan,
                        "upper_bound": np.nan,
                        "outliers_capped": 0,
                        "status": "expanded",
                        "generated_columns": ", ".join(
                            self.datetime_feature_columns_.get(source, [])
                        ),
                    }
                )
                continue

            if role in {"numeric", "boolean", "categorical"}:
                rows.append(
                    {
                        "column": source,
                        "kind": role,
                        "missing_in_fit": self.missing_counts_.get(source, 0),
                        "fill_value": self.fill_values_.get(source, ""),
                        "lower_bound": self.outlier_bounds_.get(
                            source, (np.nan, np.nan)
                        )[0],
                        "upper_bound": self.outlier_bounds_.get(
                            source, (np.nan, np.nan)
                        )[1],
                        "outliers_capped": self.outlier_counts_.get(source, 0),
                        "status": "dropped_constant"
                        if source in self.constant_columns_
                        else "retained",
                        "generated_columns": "",
                    }
                )

        for column in self.calendar_columns_:
            source = next(
                source
                for source, columns in self.datetime_feature_columns_.items()
                if column in columns
            )
            rows.append(
                {
                    "column": column,
                    "kind": "calendar",
                    "missing_in_fit": self.missing_counts_.get(source, 0),
                    "fill_value": self.fill_values_[column],
                    "lower_bound": np.nan,
                    "upper_bound": np.nan,
                    "outliers_capped": 0,
                    "status": "dropped_constant"
                    if column in self.constant_columns_
                    else "retained",
                    "generated_columns": "",
                }
            )

        for source, indicator in self.indicator_columns_.items():
            rows.append(
                {
                    "column": indicator,
                    "kind": "indicator",
                    "missing_in_fit": self.missing_counts_.get(source, 0),
                    "fill_value": "",
                    "lower_bound": np.nan,
                    "upper_bound": np.nan,
                    "outliers_capped": 0,
                    "status": "retained",
                    "generated_columns": "",
                }
            )

        self.cleaning_summary_ = pd.DataFrame(rows)
