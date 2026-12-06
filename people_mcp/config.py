"""Runtime configuration resolved from environment variables and defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    """Resolved filesystem paths for an instance of the People MCP server."""

    db_path: Path
    principals_path: Path
    audit_log_path: Path
    eib_out_dir: Path
    staging_db_path: Path

    @classmethod
    def from_env(cls, root: Path = PROJECT_ROOT) -> Settings:
        return cls(
            db_path=Path(os.environ.get("PEOPLE_MCP_DB", root / "data" / "people.duckdb")),
            principals_path=Path(
                os.environ.get("PEOPLE_MCP_PRINCIPALS", root / "config" / "principals.json")
            ),
            audit_log_path=Path(
                os.environ.get("PEOPLE_MCP_AUDIT", root / "audit" / "audit.jsonl")
            ),
            eib_out_dir=Path(os.environ.get("PEOPLE_MCP_OUT", root / "out" / "eib")),
            staging_db_path=Path(
                os.environ.get("PEOPLE_MCP_STAGING", root / "out" / "staged_changes.sqlite")
            ),
        )
