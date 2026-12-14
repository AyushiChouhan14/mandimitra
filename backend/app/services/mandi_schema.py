"""Ensure mandis columns exist on older SQLite/Postgres databases."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


def ensure_mandi_coord_columns(bind: Engine) -> None:
    """Add coord_source / coord_checked when mandis was created before those columns."""
    inspector = inspect(bind)
    if not inspector.has_table("mandis"):
        return
    names = {column["name"] for column in inspector.get_columns("mandis")}
    statements: list[str] = []
    if "coord_source" not in names:
        statements.append("ALTER TABLE mandis ADD COLUMN coord_source VARCHAR(32)")
    if "coord_checked" not in names:
        # SQLite accepts INTEGER 0/1 for boolean; Postgres uses BOOLEAN.
        dialect = bind.dialect.name
        if dialect == "sqlite":
            statements.append(
                "ALTER TABLE mandis ADD COLUMN coord_checked BOOLEAN NOT NULL DEFAULT 0"
            )
        else:
            statements.append(
                "ALTER TABLE mandis ADD COLUMN coord_checked BOOLEAN NOT NULL DEFAULT FALSE"
            )
    if not statements:
        return
    with bind.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
