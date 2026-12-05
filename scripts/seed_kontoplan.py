"""Seed BAS-kontoplanen (urval enligt seed/kontoplan.json) i SQLite.

Usage: python scripts/seed_kontoplan.py [--db sqlite:///path]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import init_db, make_engine, make_session_factory
from app.models import Konto

SEED = Path(__file__).resolve().parents[1] / "seed" / "kontoplan.json"


def seed_kontoplan(db_url: str | None = None, engine=None) -> int:
    """Idempotent: skippar konton som redan finns. Returnerar totalt antal konton.
    engine kan skickas in (t.ex. i-memory i tester); annars skapas en via db_url."""
    if engine is None:
        engine = make_engine(db_url)
    init_db(engine)
    db = make_session_factory(engine)()
    data = json.loads(SEED.read_text(encoding="utf-8"))
    added = 0
    for row in data:
        nummer = int(row["nummer"])
        if db.get(Konto, nummer):
            continue
        db.add(
            Konto(
                nummer=nummer,
                namn=row["namn"],
                klass=nummer // 1000,
                grupp=int(row.get("grupp", nummer // 100)),
                moms_sats=row.get("moms_sats"),
            )
        )
        added += 1
    db.commit()
    total = db.query(Konto).count()
    db.close()
    print(f"seedeade {added} konton; totalt {total}")
    return total


if __name__ == "__main__":
    url = None
    if len(sys.argv) > 2 and sys.argv[1] == "--db":
        url = sys.argv[2]
    seed_kontoplan(url)
