"""Hårdningssvit 1: validering av create_verifikation — positiva, negativa, false-positive/negative.

Positiva: giltiga bokningar måste accepteras (guard mot false negatives).
Negativa: otillåtna bokningar måste avvisas (guard mot false positives).
"""
import datetime as dt

import pytest

from app.services import ValidationError, annulera, create_verifikation
from tests.helpers import get_org, seed_kontoplan

D = dt.date(2026, 9, 15)


@pytest.fixture
def org_seeded(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


BALANSERAD = [
    {"konto_nummer": "6230", "debet": "1000", "kredit": ""},
    {"konto_nummer": "1630", "debet": "250", "kredit": ""},
    {"konto_nummer": "1930", "debet": "", "kredit": "1250"},
]

# ---------- positiva: måste gå igenom ----------
@pytest.mark.parametrize("rader,text", [
    (BALANSERAD, "Internet"),
    ([{"konto_nummer": "1930", "debet": "0.01", "kredit": ""},
      {"konto_nummer": "2018", "debet": "", "kredit": "0.01"}], "ören"),
    ([{"konto_nummer": "1930", "debet": "0.01", "kredit": ""},
      {"konto_nummer": "2018", "debet": "", "kredit": "0.01"}], "ett öre"),
    ([{"konto_nummer": "1930", "debet": "1000000", "kredit": ""},
      {"konto_nummer": "2018", "debet": "", "kredit": "1000000"}], "miljon"),
    (BALANSERAD, "  mellanslag runt text  "),
    (BALANSERAD, "unicode åäö 日本語 €"),
    (BALANSERAD, "x" * 300),
    ([{"konto_nummer": 6230, "debet": "500", "kredit": ""},
      {"konto_nummer": 1930, "debet": "", "kredit": "500"}], "int-kontonummer"),
])
def test_positiv_giltig_bokning(db_session, org_seeded, rader, text):
    ver = create_verifikation(db_session, org_seeded.id, D, text, rader)
    assert ver.id is not None


def test_positiv_lopande_nummer(db_session, org_seeded):
    v1 = create_verifikation(db_session, org_seeded.id, D, "ett", BALANSERAD)
    v2 = create_verifikation(db_session, org_seeded.id, D, "tva", BALANSERAD)
    assert v2.nummer == v1.nummer + 1


def test_positiv_aret_isolerar_nummer(db_session, org_seeded):
    v1 = create_verifikation(db_session, org_seeded.id, D, "2026", BALANSERAD)
    v2 = create_verifikation(db_session, org_seeded.id, dt.date(2027, 1, 5), "2027", BALANSERAD)
    assert v2.year == 2027 and v2.nummer == 1


def test_positiv_annulering_och_omnummerering(db_session, org_seeded):
    v1 = create_verifikation(db_session, org_seeded.id, D, "ett", BALANSERAD)
    mot = annulera(db_session, v1)
    assert mot.annulled_by_id == v1.id
    db_session.refresh(v1)
    assert v1.annulled_by_id == mot.id


# ---------- negativa: måste avvisas ----------
@pytest.mark.parametrize("rader,varför", [
    ([{"konto_nummer": "6230", "debet": "1000", "kredit": ""}], "obalanserad en rad"),
    ([{"konto_nummer": "6230", "debet": "1000", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "999.99"}], "örefel i balans"),
    ([], "inga rader"),
    ([{"konto_nummer": "9999", "debet": "100", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "okänt konto"),
    ([{"konto_nummer": "", "debet": "100", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "konto tomt"),
    ([{"konto_nummer": "abc", "debet": "100", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "konto inte siffra"),
    ([{"konto_nummer": "-5", "debet": "100", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "negativt kontonummer"),
    ([{"konto_nummer": "6230", "debet": "-100", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "-100"}], "negativt belopp"),
    ([{"konto_nummer": "6230", "debet": "abc", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "belopp inte siffra"),
    ([{"konto_nummer": "6230", "debet": "1e9", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "1000000000"}], "vetenskaplig notation"),
    ([{"konto_nummer": "6230", "debet": "NaN", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "NaN"),
    ([{"konto_nummer": "6230", "debet": "Infinity", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "100"}], "Infinity"),
    ([{"konto_nummer": "6230", "debet": "1000", "kredit": "1000"}], "debet och kredit samtidigt"),
    ([{"konto_nummer": "6230", "debet": "0", "kredit": "0"},
      {"konto_nummer": "1930", "debet": "", "kredit": "0"}], "alla nollor"),
    ([{"konto_nummer": "6230", "debet": "", "kredit": ""},
      {"konto_nummer": "1930", "debet": "", "kredit": "0"}], "tomma belopp"),
])
def test_negativ_avvisas(db_session, org_seeded, rader, varför):
    with pytest.raises(ValidationError):
        create_verifikation(db_session, org_seeded.id, D, "test", rader)


@pytest.mark.parametrize("text,varför", [
    ("", "tom text"),
    ("   ", "blanksteg"),
    (None, "None"),
])
def test_negativ_text_avvisas(db_session, org_seeded, text, varför):
    with pytest.raises(ValidationError):
        create_verifikation(db_session, org_seeded.id, D, text, BALANSERAD)


def test_negativ_dubbelannulering(db_session, org_seeded):
    v1 = create_verifikation(db_session, org_seeded.id, D, "ett", BALANSERAD)
    annulera(db_session, v1)
    with pytest.raises(ValidationError):
        annulera(db_session, v1)


def test_negativ_okand_organisation(db_session, org_seeded):
    with pytest.raises(Exception):
        create_verifikation(db_session, 99999, D, "x", BALANSERAD)


# ---------- false-positive guard: balanskontrollen får inte gå fel riktning ----------
def test_false_positive_summan_noll_avvisas(db_session, org_seeded):
    with pytest.raises(ValidationError):
        create_verifikation(db_session, org_seeded.id, D, "nollsumma", [
            {"konto_nummer": "6230", "debet": "0", "kredit": ""},
            {"konto_nummer": "6230", "debet": "", "kredit": "0"},
        ])


def test_false_negative_oren_precision(db_session, org_seeded):
    """0.10+0.20 vs 0.30: floatfällor får inte avvisa giltig bokning."""
    ver = create_verifikation(db_session, org_seeded.id, D, "floatfälla", [
        {"konto_nummer": "6230", "debet": "0.10", "kredit": ""},
        {"konto_nummer": "6230", "debet": "0.20", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "0.30"},
    ])
    assert sum(r.debet_ore for r in ver.rader) == 30
