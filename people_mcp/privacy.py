"""Statistical disclosure control (small-cell suppression) and field redaction.

Pure functions with zero database or transport coupling.
"""
from __future__ import annotations

from typing import Any

from .domain import MIN_CELL, REDACTED


def suppress_small_cells(
    rows: list[dict[str, Any]],
    count_key: str,
    dependent: tuple[str, ...] = (),
    *,
    min_cell: int = MIN_CELL,
) -> int:
    """Apply primary and secondary small-cell suppression in place.

    Primary suppression replaces any cell with 0 <= count < min_cell (strictly
    non-null and below min_cell) and its dependent metrics with None.
    Secondary suppression hides the next smallest non-null cell when exactly one
    cell was hidden, preventing recovery by subtracting from a visible total.

    Returns the total number of cells suppressed.
    """
    hits = [r for r in rows if r.get(count_key) is not None and r[count_key] < min_cell]
    for row in hits:
        _blank_row(row, count_key, dependent)

    suppressed = len(hits)
    if suppressed == 1:
        remaining = [r for r in rows if r.get(count_key) is not None]
        if remaining:
            victim = min(remaining, key=lambda r: r[count_key])
            _blank_row(victim, count_key, dependent)
            suppressed += 1
    return suppressed


def suppress_scalar(value: int | None, *, min_cell: int = MIN_CELL, allow_zero: bool = True) -> int | None:
    """Suppress a standalone integer count below min_cell."""
    if value is None:
        return None
    if allow_zero and value == 0:
        return 0
    return value if value >= min_cell else None


def redact_fields(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> list[str]:
    """Overwrite restricted fields in every row with the REDACTED sentinel."""
    for row in rows:
        for field in fields:
            row[field] = REDACTED
    return list(fields)


def _blank_row(row: dict[str, Any], count_key: str, dependent: tuple[str, ...]) -> None:
    row[count_key] = None
    for dep in dependent:
        if dep in row:
            row[dep] = None
    row["suppressed"] = True
