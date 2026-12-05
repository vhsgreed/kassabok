"""Delad testhjälp: seeda kontoplan, boka verifikation."""
import json
from pathlib import Path

from app.models import Konto, Organization

SEED = Path(__file__).resolve().parent.parent / "seed" / "kontoplan.json"


def seed_kontoplan(db):
    if db.query(Konto).count() == 0:
        for row in json.loads(SEED.read_text(encoding="utf-8")):
            n = row["nummer"]
            db.add(Konto(nummer=n, namn=row["namn"], klass=n // 1000,
                         grupp=n // 100, moms_sats=row.get("moms_sats")))
        db.commit()
    return db


def get_org(db, name="Test AB"):
    org = db.query(Organization).first()
    if org is None:
        org = Organization(name=name, orgnr="556000-0000")
        db.add(org)
        db.commit()
    return org
