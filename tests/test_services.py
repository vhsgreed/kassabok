import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app import models
from app.db import init_db, make_engine, make_session_factory
from app.services import ValidationError, annulera, create_verifikation


@pytest.fixture()
def db():
    engine = make_engine("sqlite://")
    init_db(engine)
    s = make_session_factory(engine)()
    org = models.Organization(name="Testföretag AB", orgnr="556677-8899")
    s.add(org)
    s.flush()
    for nummer, namn in [(1910, "Kassa"), (1930, "Bank"), (3001, "Försäljning tjänster 25%"),
                         (2611, "Utgående moms"), (2640, "Ingående moms"), (4000, "Varuinköp"),
                         (2440, "Leverantörsskulder"), (1510, "Kundfordringar"), (5410, "Hyra av lokaler")]:
        s.add(models.Konto(nummer=nummer, namn=namn, klass=nummer // 1000, grupp=nummer // 100))
    s.commit()
    yield s
    s.close()


def test_balanced_verifikation_is_created(db):
    ver = create_verifikation(
        db, org_id=db.get(models.Organization, 1).id,
        datum=date(2026, 9, 15), text="Kontantförsäljning",
        rader=[{"konto_nummer": 1910, "debet": "1250", "kredit": ""},
               {"konto_nummer": 3001, "debet": "", "kredit": "1000"},
               {"konto_nummer": 2611, "debet": "", "kredit": "250"}],
    )
    assert ver.nummer == 1 and ver.year == 2026
    assert sum(r.debet_ore for r in ver.rader) == sum(r.kredit_ore for r in ver.rader) == 125000


def test_unbalanced_verifikation_rejected(db):
    with pytest.raises(ValidationError, match="balanserar inte"):
        create_verifikation(
            db, 1, date(2026, 9, 15), text="Fel",
            rader=[{"konto_nummer": 1910, "debet": "100", "kredit": ""},
                   {"konto_nummer": 3001, "debet": "", "kredit": "90"}],
        )


def test_unknown_konto_rejected(db):
    with pytest.raises(ValidationError, match="Okänt konto"):
        create_verifikation(
            db, 1, date(2026, 9, 15), text="X",
            rader=[{"konto_nummer": 9999, "debet": "100", "kredit": ""},
                   {"konto_nummer": 3001, "debet": "", "kredit": "100"}],
        )


def test_immutability_and_annulment(db):
    ver = create_verifikation(
        db, 1, date(2026, 9, 15), text="Hyra",
        rader=[{"konto_nummer": 5410, "debet": "5000", "kredit": ""},
               {"konto_nummer": 1930, "debet": "", "kredit": "5000"}],
    )
    mot = annulera(db, ver)
    assert mot.annulled_by_id == ver.id
    assert mot.id != ver.id
    assert sum(r.debet_ore for r in mot.rader) == sum(r.kredit_ore for r in mot.rader)
    assert (mot.rader[0].debet_ore, mot.rader[0].kredit_ore) == (ver.rader[0].kredit_ore, ver.rader[0].debet_ore)
    with pytest.raises(ValidationError, match="redan annullerad"):
        annulera(db, mot)


def test_nummer_sequence_per_year(db):
    for _ in range(3):
        create_verifikation(db, 1, date(2026, 1, 10), text="A",
                            rader=[{"konto_nummer": 1910, "debet": "10", "kredit": ""},
                                   {"konto_nummer": 3001, "debet": "", "kredit": "10"}])
    ver = create_verifikation(db, 1, date(2025, 12, 1), text="Förra året",
                              rader=[{"konto_nummer": 1910, "debet": "10", "kredit": ""},
                                     {"konto_nummer": 3001, "debet": "", "kredit": "10"}])
    assert ver.year == 2025 and ver.nummer == 1
