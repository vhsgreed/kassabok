import json
from pathlib import Path

from sqlalchemy import select

from app.models import Konto

SEED = Path(__file__).resolve().parent.parent / "seed" / "kontoplan.json"
REQUIRED = [1910, 1930, 1510, 2440, 2611, 2640, 3001, 3002, 3003, 4000, 5410, 6212, 6590, 7840, 8999]


def _konton():
    data = json.loads(SEED.read_text(encoding="utf-8"))
    return data["konton"] if isinstance(data, dict) else data


def test_seed_file_structure():
    konton = _konton()
    assert 300 <= len(konton) <= 600, f"BAS-kontoplanen ska ha 300-600 konton, har {len(konton)}"  # 2026-09-21: kuraterad plan ersatt av BAS-verifierade konton
    nummer = [k["nummer"] for k in konton]
    assert len(nummer) == len(set(nummer)), "duplikat i seed"
    for k in konton:
        n = k["nummer"]
        assert isinstance(n, int) and 1000 <= n <= 9999
        assert k["namn"].strip()
        klass = k.get("klass", int(str(n)[0]))
        assert klass == int(str(n)[0]), f"{n} har fel klass"
    for req in REQUIRED:
        assert req in nummer, f"obligatoriskt konto {req} saknas i seed"


def test_seed_loads_into_db(db_session):
    from scripts.seed_kontoplan import seed_kontoplan

    seed_kontoplan(engine=db_session.get_bind())
    konton = list(db_session.scalars(select(Konto).order_by(Konto.nummer)))
    assert len(konton) >= 40
    nummer = [k.nummer for k in konton]
    assert nummer == sorted(nummer)
    assert len(nummer) == len(set(nummer))
    for k in konton:
        assert 1 <= k.klass <= 9
        assert k.klass == int(str(k.nummer)[0])
