"""Köarbetare för /nyckeltal: hämtar väntande beställningar, kör utdraget
EN gång för alla, skickar kalkylblad per beställning.

Körs av systemd-timern saldobok-nyckeltal.timer (se deploy/cubi/). Alltid
säker att köra för hand: `cd /home/karl/saldobok && .venv/bin/python scripts/nyckeltal_worker.py`
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _ladd_env() -> None:
    """Läs .env om den finns (systemd läser den via EnvironmentFile, men
    manuella starter och cron gör det inte). Befintliga variabler vinner."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for rad in env.read_text().splitlines():
        rad = rad.strip()
        if not rad or rad.startswith("#") or "=" not in rad:
            continue
        nyckel, _, varde = rad.partition("=")
        os.environ.setdefault(nyckel.strip(), varde.strip().strip('"').strip("'"))


_ladd_env()

from app import nyckeltal  # noqa: E402
from app.db import init_db, make_engine, make_session_factory  # noqa: E402


def main() -> int:
    engine = make_engine()
    init_db(engine)  # create_all: nya tabeller skapas sig själva
    db = make_session_factory(engine)()
    try:
        utfall = nyckeltal.kor_en_omgang(db, log=print)
    finally:
        db.close()
    print(f"nyckeltal-worker: {utfall}")
    return 1 if utfall.get("fel") and not utfall.get("skickade") else 0


if __name__ == "__main__":
    raise SystemExit(main())
