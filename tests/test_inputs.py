"""Hårdningssvit 2: indata/regex — email, datum, decimalformat, whitespace, unicode, injectionsträngar."""
import datetime as dt

import pytest

from app.security import hash_password, verify_password
from app.services import ValidationError, create_verifikation
from tests.helpers import get_org, seed_kontoplan

D = dt.date(2026, 9, 15)

BALANSERAD = [
    {"konto_nummer": "6230", "debet": "1000", "kredit": ""},
    {"konto_nummer": "1630", "debet": "250", "kredit": ""},
    {"konto_nummer": "1930", "debet": "", "kredit": "1250"},
]


@pytest.fixture
def org_seeded(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


# ---------- decimalformat ----------
@pytest.mark.parametrize("belopp", ["1250", "1250.00", "1250.5", "  1250  ", "1 250,00", "1250,50"])
def test_decimalformat_accepteras(db_session, org_seeded, belopp):
    ver = create_verifikation(db_session, org_seeded.id, D, "format", [
        {"konto_nummer": "1930", "debet": belopp, "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": belopp},
    ])
    assert sum(r.debet_ore for r in ver.rader) == sum(r.kredit_ore for r in ver.rader)


@pytest.mark.parametrize("belopp", ["12.50.00", "1,2,5", "1250.", ".", ",", "1 2 5 0..", "⁵", "½"])
def test_ogiltigt_decimalformat_avvisas(db_session, org_seeded, belopp):
    with pytest.raises(ValidationError):
        create_verifikation(db_session, org_seeded.id, D, "format", [
            {"konto_nummer": "1930", "debet": belopp, "kredit": ""},
            {"konto_nummer": "2018", "debet": "", "kredit": belopp},
        ])


# ---------- beloppsgränser ----------
@pytest.mark.parametrize("belopp,giltigt", [
    ("99999999.99", True),
    ("100000000", False),      # över tak: hundra miljoner avvisas
    ("0.009", False),          # under öre-precision
])
def test_beloppsgranser(db_session, org_seeded, belopp, giltigt):
    rader = [
        {"konto_nummer": "1930", "debet": belopp, "kredit": ""},
        {"konto_nummer": "2018", "debet": "", "kredit": belopp},
    ]
    if giltigt:
        assert create_verifikation(db_session, org_seeded.id, D, "gräns", rader) is not None
    else:
        with pytest.raises(ValidationError):
            create_verifikation(db_session, org_seeded.id, D, "gräns", rader)


# ---------- lösenord ----------
@pytest.mark.parametrize("pwd", ["lösenord123", "p@ss w0rd!", "åäö" * 10, "x" * 72])
def test_hash_runda_tripp(pwd):
    h = hash_password(pwd)
    assert h != pwd and verify_password(pwd, h) and not verify_password(pwd + "x", h)


def test_hash_olika_salt():
    assert hash_password("samma") != hash_password("samma")


# ---------- sessionstoken ----------
def test_session_cookie_signed():
    from app.security import sign_session, unsign_session
    tok = sign_session({"uid": 1, "oid": 2})
    assert unsign_session(tok) == {"uid": 1, "oid": 2}


def test_session_cookie_forged_rejected():
    from app.security import sign_session, unsign_session
    assert unsign_session("förjätten.signature.här") is None
    assert unsign_session("") is None
    tok = sign_session({"uid": 1})
    assert unsign_session(tok[:-3] + "xyz") is None  # ändrad signatur


# ---------- datum ----------
@pytest.mark.parametrize("iso", ["2026-09-15", "2026-02-28", "2024-02-29"])  # skottår ok
def test_giltigt_datum(iso):
    assert dt.date.fromisoformat(iso)


@pytest.mark.parametrize("iso", ["2026-02-29", "2026-13-01", "2026-09-31", "15/09/2026", ""])
def test_ogiltigt_datum(iso):
    with pytest.raises(ValueError):
        dt.date.fromisoformat(iso)


# ---------- XSS/injection-strängar i text måste överleva lagring oförändrade ----------
@pytest.mark.parametrize("farlig", [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "'; DROP TABLE verifikationer; --",
    '"onmouseover="alert(1)',
    "{{ 7*7 }}",
    "<b>bold</b>",
    "Robert'); DROP TABLE Students;--",
])
def test_farlig_text_lagras_oforandrad(db_session, org_seeded, farlig):
    ver = create_verifikation(db_session, org_seeded.id, D, farlig, BALANSERAD)
    assert ver.text == farlig  # lagring rör inte datan; escaping sker i mallen
