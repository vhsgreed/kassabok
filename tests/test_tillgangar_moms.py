"""Anläggningstillgångar (register + avskrivningar) och momsredovisning."""
import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import (
    ValidationError,
    annulera,
    avskrivningar_att_bokfora,
    avskrivningsplan,
    bokfor_arets_avskrivningar,
    bokfor_momsbetalning,
    bokfor_momsredovisning,
    bokslut_status,
    create_verifikation,
    konto_saldon,
    moms_kvar_att_redovisa,
    moms_redovisningskonto_saldo,
    momsdeklaration,
    momsrapport,
    skapa_tillgang,
)
from tests.helpers import get_org, seed_kontoplan


@pytest.fixture()
def org(db_session):
    seed_kontoplan(db_session)
    return get_org(db_session)


def _rader(ver):
    return {r.konto_nummer: (r.debet_ore, r.kredit_ore) for r in ver.rader}


# ---------- anläggningstillgångar ----------
def test_plan_forsta_aret_fran_inkopsmanaden(org, db_session):
    tg = skapa_tillgang(db_session, org.id, "Dator", "datorer", dt.date(2025, 10, 15), 3600000, 3)
    plan = avskrivningsplan(tg)
    assert [(p["ar"], p["belopp"]) for p in plan] == [
        (2025, 300000), (2026, 1200000), (2027, 1200000), (2028, 900000)]  # okt–dec = 3 mån
    assert plan[-1]["restvarde"] == 0


def test_bokfor_inkop_med_moms(org, db_session):
    skapa_tillgang(db_session, org.id, "Bil", "bilar", dt.date(2025, 3, 1), 20000000, 5,
                   bokfor_inkop=True, betalkonto=1930, moms_sats=25)
    s = konto_saldon(db_session, org.id)
    assert s[1240] == 20000000 and s[2641] == 5000000 and s[1930] == -25000000


def test_avskrivningar_i_ordning_och_annullering(org, db_session):
    a = skapa_tillgang(db_session, org.id, "Hylla", "inventarier", dt.date(2024, 1, 10), 1200000, 5)
    b = skapa_tillgang(db_session, org.id, "Skrivbord", "inventarier", dt.date(2024, 7, 1), 600000, 5)
    with pytest.raises(ValidationError):   # 2024 är inte bokfört än
        bokfor_arets_avskrivningar(db_session, org.id, 2025)
    v24 = bokfor_arets_avskrivningar(db_session, org.id, 2024)
    summa = {}
    for r in v24.rader:
        d, k = summa.get(r.konto_nummer, (0, 0))
        summa[r.konto_nummer] = (d + r.debet_ore, k + r.kredit_ore)
    assert summa == {7832: (240000 + 60000, 0), 1229: (0, 300000)}  # hylla helår, skrivbord jul–dec
    ver25 = bokfor_arets_avskrivningar(db_session, org.id, 2025)
    assert (a.avskrivet_ore, b.avskrivet_ore, a.avskrivet_tom_ar) == (480000, 180000, 2025)
    with pytest.raises(ValidationError):   # redan bokfört
        bokfor_arets_avskrivningar(db_session, org.id, 2025)
    # annullera 2025: båda tillgångarna (samma ack-konto) backas korrekt till 2024
    annulera(db_session, ver25)
    assert (a.avskrivet_ore, b.avskrivet_ore) == (240000, 60000)
    assert a.avskrivet_tom_ar == b.avskrivet_tom_ar == 2024
    assert avskrivningar_att_bokfora(db_session, org.id, 2025)["summa"] == 360000
    assert bokslut_status(db_session, org.id, 2025)["avskrivningar"]["summa"] == 360000


def test_validering_tillgang(org, db_session):
    for kwargs in ({"kategori": "x"}, {"varde_ore": 0}, {"livslangd_ar": 0}, {"namn": " "}):
        args = {"namn": "T", "kategori": "datorer", "anskaffad": dt.date(2025, 1, 1),
                "varde_ore": 100, "livslangd_ar": 3} | kwargs
        with pytest.raises(ValidationError):
            skapa_tillgang(db_session, org.id, **args)


# ---------- moms ----------
def _forsaljning(db, org, datum, netto_kr, sats=25):
    utg = {25: "2611", 12: "2621", 6: "2631"}[sats]
    moms = netto_kr * sats / 100
    return create_verifikation(db, org.id, datum, "Sälj", [
        {"konto_nummer": "1930", "debet": f"{netto_kr + moms:.2f}"},
        {"konto_nummer": "3001", "kredit": f"{netto_kr:.2f}"},
        {"konto_nummer": utg, "kredit": f"{moms:.2f}", "moms_sats": sats}])


def _inkop(db, org, datum, netto_kr):
    return create_verifikation(db, org.id, datum, "Köp", [
        {"konto_nummer": "6212", "debet": f"{netto_kr:.2f}"},
        {"konto_nummer": "2641", "debet": f"{netto_kr * 0.25:.2f}", "moms_sats": 25},
        {"konto_nummer": "1930", "kredit": f"{netto_kr * 1.25:.2f}"}])


def test_deklarationsrutor(org, db_session):
    _forsaljning(db_session, org, dt.date(2026, 1, 10), 10000)
    _forsaljning(db_session, org, dt.date(2026, 2, 10), 1000, sats=12)
    _inkop(db_session, org, dt.date(2026, 3, 1), 2000)
    _forsaljning(db_session, org, dt.date(2026, 4, 1), 999)  # nästa kvartal
    r = momsdeklaration(db_session, org.id, dt.date(2026, 1, 1), dt.date(2026, 3, 31))
    assert (r["05"], r["10"], r["11"], r["12"], r["48"], r["49"]) == (1100000, 250000, 12000, 0, 50000, 212000)


def test_redovisning_och_betalning(org, db_session):
    _forsaljning(db_session, org, dt.date(2026, 1, 10), 10000)
    _inkop(db_session, org, dt.date(2026, 3, 1), 2000)
    q1 = (dt.date(2026, 1, 1), dt.date(2026, 3, 31))
    ver = bokfor_momsredovisning(db_session, org.id, *q1)
    assert ver.datum == q1[1]
    assert _rader(ver) == {2611: (250000, 0), 2641: (0, 50000), 2650: (0, 200000)}
    assert moms_kvar_att_redovisa(db_session, org.id, *q1) == {}
    # rapporter/deklaration visar fortfarande perioden
    assert momsrapport(db_session, org.id, 2026)["att_betala"] == 200000
    assert momsdeklaration(db_session, org.id, *q1)["49"] == 200000
    with pytest.raises(ValidationError):
        bokfor_momsredovisning(db_session, org.id, *q1)
    # sen bokning i perioden -> bara skillnaden redovisas
    _inkop(db_session, org, dt.date(2026, 3, 15), 400)
    diff = bokfor_momsredovisning(db_session, org.id, *q1)
    assert _rader(diff) == {2641: (0, 10000), 2650: (10000, 0)}
    assert moms_redovisningskonto_saldo(db_session, org.id) == 190000
    bet = bokfor_momsbetalning(db_session, org.id, dt.date(2026, 5, 12), 1630)
    assert _rader(bet) == {2650: (190000, 0), 1630: (0, 190000)}
    assert moms_redovisningskonto_saldo(db_session, org.id) == 0
    with pytest.raises(ValidationError):
        bokfor_momsbetalning(db_session, org.id, dt.date(2026, 5, 12), 1930)


def test_aterbetalning_nar_ingaende_overstiger(org, db_session):
    _inkop(db_session, org, dt.date(2026, 2, 1), 4000)
    bokfor_momsredovisning(db_session, org.id, dt.date(2026, 1, 1), dt.date(2026, 3, 31))
    assert moms_redovisningskonto_saldo(db_session, org.id) == -100000
    ver = bokfor_momsbetalning(db_session, org.id, dt.date(2026, 5, 1), 1930)
    assert _rader(ver) == {1930: (100000, 0), 2650: (0, 100000)}


def test_annullerad_redovisning_blir_ej_redovisad(org, db_session):
    _forsaljning(db_session, org, dt.date(2026, 1, 10), 100)
    ver = bokfor_momsredovisning(db_session, org.id, dt.date(2026, 1, 1), dt.date(2026, 3, 31))
    annulera(db_session, ver)
    assert moms_kvar_att_redovisa(db_session, org.id, dt.date(2026, 1, 1), dt.date(2026, 3, 31)) == {2611: -2500}


# ---------- HTTP ----------
def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def test_sidorna_via_http():
    c = TestClient(create_app("sqlite://"), raise_server_exceptions=False)
    c.post("/register", data={"accept_terms": "1", "email": "t@x.se", "password": "hemligt123",
                              "org_name": "T AB", "csrf_token": _csrf(c.get("/register").text)})
    tok = _csrf(c.get("/tillgangar").text)
    r = c.post("/tillgangar", data={"csrf_token": tok, "namn": "Laptop", "kategori": "datorer",
                                    "anskaffad": "2025-01-15", "varde": "30 000", "livslangd": "3"})
    assert "Tillgången är registrerad" in r.text and "Laptop" in r.text
    r = c.post("/tillgangar/avskrivningar/2025", data={"csrf_token": tok})
    assert "Årets avskrivningar är bokförda" in r.text
    tid = re.search(r'/tillgangar/(\d+)"', r.text).group(1)
    assert "Avskrivningsplan" in c.get(f"/tillgangar/{tid}").text
    # moms
    data = {"csrf_token": tok, "datum": "2026-01-10", "text": "Sälj",
            "rad_0_konto": "1930", "rad_0_debet": "1250", "rad_1_konto": "3001", "rad_1_kredit": "1250",
            "rad_1_moms": "25", "rad_1_brutto": "1"}
    assert c.post("/verifikationer/ny", data=data, follow_redirects=False).status_code == 303
    page = c.get("/moms?ar=2026").text
    assert "Ej redovisad" in page and "250,00" in page
    r = c.post("/moms/2026/q1/redovisa", data={"csrf_token": tok})
    assert "Redovisad" in r.text and "Moms att betala: <b>250,00" in r.text
    r = c.post("/moms/betalning", data={"csrf_token": tok, "datum": "2026-05-12", "konto": "1930", "ar": "2026"})
    assert "Betalningen är bokförd" in r.text
