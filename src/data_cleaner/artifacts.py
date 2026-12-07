"""Reproducibility helpers: data fingerprints and environment metadata."""

from __future__ import annotations

import datetime as dt
import decimal
import hashlib
import json
import math
import platform
import struct
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd
import sklearn

from ._roles import _series_kind
from ._version import __version__


def package_versions() -> dict[str, str]:
    """Return the versions of the runtime that produced an artifact."""
    return {
        "python": platform.python_version(),
        "pandas": pd.__version__,
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "universal_data_cleaner": __version__,
    }


def _json_default(value: object) -> str:
    """Render unknown scalar types (timestamps, decimals) for JSON encoding."""
    return str(value)


def _canonical_number(value: Any) -> float | str | None:
    """Normalize a number so JSON hashing is stable and NaN-safe."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(number):
        return "nan"
    if math.isinf(number):
        return "inf" if number > 0 else "-inf"
    return round(number, 10)


def _column_stats(series: pd.Series) -> dict[str, object]:
    kind = _series_kind(series)
    stats: dict[str, object] = {
        "name": str(series.name),
        "kind": kind,
        "nulls": int(series.isna().sum()),
    }

    if kind == "numeric":
        numeric = pd.to_numeric(series, errors="coerce")
        numeric = numeric.replace([np.inf, -np.inf], np.nan).dropna()
        stats.update(
            {
                "count": int(numeric.size),
                "mean": _canonical_number(numeric.mean()) if numeric.size else None,
                "std": _canonical_number(numeric.std()) if numeric.size > 1 else None,
                "min": _canonical_number(numeric.min()) if numeric.size else None,
                "max": _canonical_number(numeric.max()) if numeric.size else None,
            }
        )
    elif kind == "boolean":
        valid = series.dropna()
        flags = valid.astype(bool)
        stats.update(
            {
                "count": int(valid.size),
                "true": int(flags.sum()),
                "false": int((~flags).sum()),
            }
        )
    elif kind == "datetime":
        valid = series.dropna()
        stats.update(
            {
                "count": int(valid.size),
                "min": str(valid.min()) if not valid.empty else None,
                "max": str(valid.max()) if not valid.empty else None,
            }
        )
    else:
        try:
            unique: int | None = int(series.nunique(dropna=True))
        except TypeError:
            unique = None
        stats.update({"count": int(series.notna().sum()), "unique": unique})

    return stats


def fingerprint_dataframe(
    frame: pd.DataFrame, columns: Sequence[str] | None = None
) -> str:
    """Return a stable SHA-256 fingerprint of a frame's schema and summary stats.

    The hash deliberately excludes raw values: it is a lineage fingerprint, not
    a row-level checksum. Column order participates in the hash, and summary
    statistics are rounded so the result is stable across platforms.

    Parameters
    ----------
    frame:
        DataFrame to fingerprint.
    columns:
        Optional subset/order of columns. Defaults to all columns in frame
        order.

    Raises
    ------
    TypeError
        If ``frame`` is not a pandas DataFrame.
    ValueError
        If ``frame`` has duplicate column names.
    KeyError
        If a requested column is missing from ``frame``.
    """
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("frame must be a pandas DataFrame")
    if frame.columns.has_duplicates:
        duplicates = frame.columns[frame.columns.duplicated()].tolist()
        raise ValueError(f"Duplicate column names are not allowed: {duplicates}")

    if columns is None:
        selected = list(frame.columns)
    else:
        selected = [str(column) for column in columns]
        missing = [column for column in selected if column not in frame.columns]
        if missing:
            raise KeyError(f"Columns not found in frame: {missing}")

    payload = {
        "n_rows": len(frame),
        "n_columns": len(selected),
        "columns": [_column_stats(frame[column]) for column in selected],
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_CONTENT_FORMAT = b"udc-content-v1"


def _update_blob(hasher: Any, payload: bytes) -> None:
    """Feed a length-prefixed blob so concatenation stays unambiguous."""
    hasher.update(len(payload).to_bytes(8, "little"))
    hasher.update(payload)


def _scalar_bytes(value: Any) -> bytes:
    """Encode one scalar exactly, with a type tag and a null sentinel."""
    if value is None or value is pd.NA or value is pd.NaT:
        return b"\x00"
    if isinstance(value, (bool, np.bool_)):
        return b"\x01" + (b"\x01" if bool(value) else b"\x00")
    if isinstance(value, (int, np.integer)):
        return b"\x02" + str(int(value)).encode("ascii")
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if math.isnan(number):
            return b"\x00"
        return b"\x03" + struct.pack("<d", number)
    if isinstance(value, str):
        return b"\x04" + value.encode("utf-8", "surrogatepass")
    if isinstance(value, (bytes, bytearray)):
        return b"\x05" + bytes(value)
    if isinstance(value, np.datetime64):
        return b"\x06" + pd.Timestamp(value).isoformat().encode("utf-8")
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return b"\x06" + value.isoformat().encode("utf-8")
    if isinstance(value, decimal.Decimal):
        return b"\x07" + str(value).encode("ascii")
    if isinstance(value, dt.timedelta):
        return b"\x08" + str(value).encode("ascii")
    if isinstance(value, tuple):
        parts = [_scalar_bytes(item) for item in value]
        joined = b"".join(len(part).to_bytes(4, "little") + part for part in parts)
        return b"\x09" + joined
    rendered = f"{type(value).__module__}.{type(value).__qualname__}:{value}"
    return b"\x0a" + rendered.encode("utf-8", "surrogatepass")


def _to_numpy(series: pd.Series, dtype: str, na_value: Any) -> np.ndarray[Any, Any]:
    """Convert to a fixed-width numpy array, tolerating older pandas behaviour."""
    try:
        return series.to_numpy(dtype=dtype, na_value=na_value)
    except TypeError:  # pragma: no cover - defensive across pandas minors
        return series.to_numpy(dtype=dtype)


def _column_content(series: pd.Series) -> bytes:
    """Digest one column's dtype and exact values, independent of row count."""
    hasher = hashlib.sha256()
    dtype = series.dtype
    if pd.api.types.is_datetime64_any_dtype(dtype) and getattr(dtype, "tz", None):
        # A timezone-aware column is hashed by UTC instant, so the same
        # instants expressed in different zones produce the same digest.
        dtype_tag = "datetime64[ns, UTC]"
    else:
        dtype_tag = str(dtype)
    _update_blob(hasher, dtype_tag.encode("utf-8"))

    if isinstance(dtype, pd.CategoricalDtype):
        codes = series.cat.codes.to_numpy(dtype="int64", na_value=-1)
        hasher.update(codes.astype("<i8", copy=False).tobytes())
        _update_blob(hasher, b"ordered" if dtype.ordered else b"unordered")
        _update_blob(hasher, str(dtype.categories.dtype).encode("utf-8"))
        for category in dtype.categories:
            _update_blob(hasher, _scalar_bytes(category))
    elif pd.api.types.is_bool_dtype(dtype):
        values = _to_numpy(series, "uint8", 0)
        hasher.update(values.astype(np.uint8, copy=False).tobytes())
    elif pd.api.types.is_unsigned_integer_dtype(dtype):
        values = _to_numpy(series, "<u8", 0)
        hasher.update(values.astype("<u8", copy=False).tobytes())
    elif pd.api.types.is_integer_dtype(dtype):
        values = _to_numpy(series, "<i8", 0)
        hasher.update(values.astype("<i8", copy=False).tobytes())
    elif pd.api.types.is_float_dtype(dtype):
        values = _to_numpy(series, "<f8", np.nan)
        nan_mask = np.isnan(values)
        if nan_mask.any():
            values = values.copy()
            values[nan_mask] = np.nan
        hasher.update(values.tobytes())
    elif pd.api.types.is_complex_dtype(dtype):
        values = _to_numpy(series, "<c16", complex(np.nan, np.nan))
        hasher.update(values.astype("<c16", copy=False).tobytes())
    elif pd.api.types.is_datetime64_any_dtype(dtype):
        if getattr(dtype, "tz", None) is not None:
            series = series.dt.tz_convert("UTC").dt.tz_localize(None)
        values = series.to_numpy(dtype="datetime64[ns]")
        hasher.update(values.view("<i8").tobytes())
    elif pd.api.types.is_timedelta64_dtype(dtype):
        values = series.to_numpy(dtype="timedelta64[ns]")
        hasher.update(values.view("<i8").tobytes())
    else:
        for value in series.to_numpy(dtype=object):
            _update_blob(hasher, _scalar_bytes(value))
    return hasher.digest()


def _index_content(index: pd.Index) -> bytes:
    """Digest an index, including level dtypes for a MultiIndex."""
    hasher = hashlib.sha256()
    _update_blob(hasher, str(index.dtype).encode("utf-8"))
    if isinstance(index, pd.MultiIndex):
        _update_blob(hasher, str(index.nlevels).encode("ascii"))
        for level in range(index.nlevels):
            _update_blob(
                hasher, _column_content(pd.Series(index.get_level_values(level)))
            )
    else:
        _update_blob(hasher, _column_content(pd.Series(index)))
    return hasher.digest()


def content_fingerprint(
    frame: pd.DataFrame,
    columns: Sequence[str] | None = None,
    *,
    include_index: bool = False,
) -> str:
    """Return an exact, order-sensitive SHA-256 fingerprint of a frame's values.

    Unlike :func:`fingerprint_dataframe`, this hashes the raw cell values, so it
    changes when any value, dtype, column order, or row order changes. Floating
    point NaNs are canonicalized and missing values are encoded explicitly, but
    otherwise values are compared exactly. Integer columns are hashed at full
    64-bit width, so distinct values above ``2**53`` remain distinguishable.

    The result is a checksum, not a signature: it proves two frames are
    identical, but a low-entropy frame can be guessed by brute force. Do not
    treat it as anonymization.

    Parameters
    ----------
    frame:
        DataFrame to fingerprint.
    columns:
        Optional subset/order of columns. Defaults to all columns in frame
        order.
    include_index:
        Include index labels and dtypes in the hash. Defaults to ``False`` so
        the fingerprint describes the data independent of row labels.

    Raises
    ------
    TypeError
        If ``frame`` is not a pandas DataFrame.
    ValueError
        If ``frame`` has duplicate column names.
    KeyError
        If a requested column is missing from ``frame``.
    """
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("frame must be a pandas DataFrame")
    if frame.columns.has_duplicates:
        duplicates = frame.columns[frame.columns.duplicated()].tolist()
        raise ValueError(f"Duplicate column names are not allowed: {duplicates}")

    if columns is None:
        selected: list[Any] = list(frame.columns)
    else:
        selected = [str(column) for column in columns]
        missing = [column for column in selected if column not in frame.columns]
        if missing:
            raise KeyError(f"Columns not found in frame: {missing}")

    hasher = hashlib.sha256()
    _update_blob(hasher, _CONTENT_FORMAT)
    _update_blob(hasher, len(frame).to_bytes(8, "little"))
    _update_blob(hasher, len(selected).to_bytes(8, "little"))
    if include_index:
        _update_blob(hasher, _index_content(frame.index))
    for column in selected:
        series = frame[column]
        _update_blob(hasher, str(column).encode("utf-8"))
        _update_blob(hasher, _column_content(series))
    return hasher.hexdigest()


def assert_content_stable(
    frame: pd.DataFrame, expected: str, *, name: str = "frame"
) -> None:
    """Raise ``ValueError`` when ``frame`` does not match ``expected`` exactly.

    ``expected`` is a fingerprint produced by :func:`content_fingerprint`.
    """
    actual = content_fingerprint(frame)
    if not compare_fingerprints(actual, expected):
        raise ValueError(
            f"{name} content fingerprint {actual} does not match expected "
            f"{expected}. Values, dtypes, or row order changed."
        )


#: Format tag for the manifest integrity digest.
_INTEGRITY_FORMAT = b"udc-artifact-integrity-v1"


def _manifest_digest(manifest: dict[str, object]) -> str:
    """Digest a manifest's canonical JSON, excluding the integrity record."""
    body = {key: value for key, value in manifest.items() if key != "integrity"}
    encoded = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    hasher = hashlib.sha256()
    hasher.update(_INTEGRITY_FORMAT)
    hasher.update(encoded.encode("utf-8"))
    return hasher.hexdigest()


def _artifact_integrity(manifest: dict[str, object]) -> dict[str, str]:
    """Build the integrity record embedded in a saved artifact manifest."""
    return {
        "algorithm": "sha256",
        "scope": "manifest",
        "digest": _manifest_digest(manifest),
    }


def _verify_artifact_integrity(manifest: dict[str, object]) -> bool:
    """Return ``True`` when the manifest matches its embedded digest."""
    record = manifest.get("integrity")
    if not isinstance(record, dict):
        return False
    if record.get("algorithm") != "sha256" or record.get("scope") != "manifest":
        return False
    return compare_fingerprints(str(record.get("digest")), _manifest_digest(manifest))


def compare_fingerprints(left: str, right: str) -> bool:
    """Return ``True`` when two fingerprints are identical."""
    return left == right


def assert_schema_stable(
    frame: pd.DataFrame, expected: str, *, name: str = "frame"
) -> None:
    """Raise ``ValueError`` when ``frame`` does not match ``expected``.

    ``expected`` is a fingerprint produced by :func:`fingerprint_dataframe`.
    """
    actual = fingerprint_dataframe(frame)
    if not compare_fingerprints(actual, expected):
        raise ValueError(
            f"{name} fingerprint {actual} does not match expected {expected}. "
            "The schema or summary statistics changed."
        )
