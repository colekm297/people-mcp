"""Conversational People Analytics platform built on real public federal workforce data.

Combines OPM Federal Workforce Data (14 monthly snapshots + hiring & separations),
OPM FEVS 2024 organizational climate survey (weighted), O*NET 31.1 occupation skills
via the official EEOC crosswalk, and Anthropic's December 2026 Economic Index for
observed AI task exposure—all behind deterministic RBAC and n < 5 disclosure control.
"""
from __future__ import annotations

__all__ = ["__version__"]
__version__ = "0.2.0"
