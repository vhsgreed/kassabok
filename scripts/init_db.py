"""Initialize the database schema (create all tables)."""
from __future__ import annotations

import argparse

from app import models  # noqa: F401 — register models on Base.metadata
from app.db import Base, make_engine


def init_db(database_url: str | None = None) -> None:
    engine = make_engine(database_url)
    Base.metadata.create_all(engine)
    print(f"Schema created on {engine.url}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--database-url", default=None)
    args = ap.parse_args()
    init_db(args.database_url)
