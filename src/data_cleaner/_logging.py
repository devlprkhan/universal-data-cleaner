"""Structured logging helpers.

Every event carries a ``data_cleaner`` payload on the log record, so a JSON
formatter or an aggregator can key on ``record.data_cleaner["event"]`` without
parsing prose. Event names are part of the documented operational surface; keep
them stable once released.
"""

from __future__ import annotations

import logging
from typing import Any


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str | None = None,
    /,
    **fields: Any,
) -> None:
    """Emit one log record with a stable ``data_cleaner`` payload.

    Parameters
    ----------
    logger:
        Logger to write through, usually the module logger.
    level:
        Standard :mod:`logging` level, for example ``logging.WARNING``.
    event:
        Stable dotted event name, for example ``"artifact.integrity_failed"``.
    message:
        Human-readable message. Defaults to the event name.
    fields:
        Additional JSON-friendly context stored under ``record.data_cleaner``.
    """
    logger.log(
        level,
        message or event,
        extra={"data_cleaner": {"event": event, **fields}},
    )
