"""Stable exception types and machine-readable error categories.

Each public exception exposes a ``category`` class attribute so callers and log
pipelines can branch on a stable string instead of parsing messages. Existing
base classes are preserved: every type below is still a ``ValueError`` or a
``RuntimeError`` where it was before.
"""

from __future__ import annotations


class DataCleanerError(Exception):
    """Base class for package errors that expose a stable category."""

    #: Machine-readable category shared by every instance of this class.
    category: str = "data_cleaner"


class ContractVersionError(DataCleanerError, ValueError):
    """Raised when a serialized contract declares an unsupported version."""

    category = "contract_version"


class ArtifactError(DataCleanerError):
    """Base class for artifact persistence and loading errors."""

    category = "artifact"


class ArtifactCompatibilityError(ArtifactError, RuntimeError):
    """Raised when a saved artifact cannot be loaded by this library version."""

    category = "artifact_compatibility"


class ArtifactIntegrityError(ArtifactError):
    """Raised when an artifact manifest fails its integrity check."""

    category = "artifact_integrity"
