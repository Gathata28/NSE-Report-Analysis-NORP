"""SQLite helpers shared by NORP scripts."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


def connect(database: str | Path) -> sqlite3.Connection:
    """Open a NORP database with integrity enforcement enabled."""
    connection = sqlite3.connect(database)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def integrity_errors(connection: sqlite3.Connection) -> list[tuple[Any, ...]]:
    """Return SQLite foreign-key violations for an open connection."""
    return connection.execute("PRAGMA foreign_key_check").fetchall()
