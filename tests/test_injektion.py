"""Injektionstester för inmatningsfälten (inte bara filuppladdning).

Angreppen nedan är de som faktiskt går att göra mot ett bokföringssystem:
texten på en verifikation och namnet på ett konto kan komma från en importerad
bankfil eller SIE-fil, alltså utifrån, och den texten hamnar sedan i HTML, i
CSV-export, i SIE-export och i HTTP-huvuden.
"""
import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient

from app import export as exporter
from app import models
from app.export import _csv_sakert, _sie_text
from app.main import create_app
from app.services import create_verifikation
from tests.helpers import get_org, seed_kontoplan

XSS = '<script>alert("xss")</script>'
XSS_ATTR = '" onmouseover="alert(1)'
FORMEL = '=cmd|\' /c calc\'!A0'
SIE_INJEKTION = 'Faktura"\n#VER A 999 20260101 "Falsk verifikation'


@pytest.fixture()
def app():
    return create_app("sqlite://")


def _csrf(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def _login(c, epost="a@example.se"):
    tok = _csrf(c.get("/register").text)
    r = c.post("/register", data={"accept_terms": "1", "email": epost, "password": "hemligt123",
                                  "org_name": XSS, "orgnr": "", "csrf_token": tok},
               follow_redirects=False)
    assert r.status_code == 303


# ---------- XSS ----------
def test_skript_i_verifikationstext_renderas_som_text(app):
    c = TestClient(app, raise_server_exceptions=False)
    _login(c)
    sida = c.get("/verifikationer/ny").text
    r = c.post("/verifikationer/ny", data={
        "csrf_token": _csrf(sida), "datum": "2026-03-01", "text": XSS,
        "rad_0_konto": "5410", "rad_0_debet": "100",
        "rad_1_konto": "1930", "rad_1_kredit": "100"}, follow_redirects=False)
    assert r.status_code == 303
    html = c.get("/verifikationer").text
    assert XSS not in html                      # inte som rå HTML
    assert "&lt;script&gt;" in html             # utan escapead


def test_skript_i_foretagsnamn_renderas_som_text(app):
    c = TestClient(app, raise_server_exceptions=False)
    _login(c)
    html = c.get("/dashboard").text
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_attributbrytande_kontonamn_escapas(app):
    c = TestClient(app, raise_server_exceptions=False)
    _login(c)
    sida = c.get("/kontoplan").text
    r = c.post("/kontoplan", data={"nummer": "4999", "namn": XSS_ATTR, "csrf_token": _csrf(sida)},
               follow_redirects=False)
    assert r.status_code == 303
    html = c.get("/kontoplan").text
    assert 'onmouseover="alert(1)"' not in html
    assert "&#34;" in html or "&quot;" in html


def test_felmeddelande_i_query_escapas(app):
    """?fel= visas i verifikationsvyn — den får inte bli en XSS-väg."""
    c = TestClient(app, raise_server_exceptions=False)
    _login(c)
    sida = c.get("/verifikationer/ny").text
    c.post("/verifikationer/ny", data={
        "csrf_token": _csrf(sida), "datum": "2026-03-01", "text": "ok",
        "rad_0_konto": "5410", "rad_0_debet": "100",
        "rad_1_konto": "1930", "rad_1_kredit": "100"}, follow_redirects=False)
    vid = max(int(m) for m in re.findall(r'/verifikationer/(\d+)"', c.get("/verifikationer").text))
    html = c.get(f"/verifikationer/{vid}?fel={XSS}").text
    assert "<script>alert" not in html


# ---------- CSV-formelinjektion ----------
@pytest.mark.parametrize("varde", ["=1+1", "+1", "-1+1", "@SUM(A1)", "\tstart", "\rstart", FORMEL])
def test_formelvarden_neutraliseras(varde):
    assert _csv_sakert(varde).startswith("'")


@pytest.mark.parametrize("varde", ["Hyra mars", "1234", "Café & Co", ""])
def test_vanlig_text_lamnas_orord(varde):
    assert _csv_sakert(varde) == varde


def test_csv_export_neutraliserar_formel_i_verifikationstext(db_session):
    seed_kontoplan(db_session)
    org = get_org(db_session)
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), FORMEL, [
        {"konto_nummer": "5410", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    data = exporter.collect(db_session, org.id)
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(exporter.render_csv_zip(data)))
    rader = z.read("verifikationsrader.csv").decode("utf-8")
    assert "'" + FORMEL in rader
    assert "\n" + FORMEL not in rader and ";" + FORMEL not in rader


# ---------- SIE-injektion ----------
def test_sie_text_tar_bort_radbrytningar_och_citat():
    ut = _sie_text(SIE_INJEKTION)
    assert "\n" not in ut and "\r" not in ut
    assert '"' not in ut


def test_sie_export_far_inte_extra_poster(db_session):
    seed_kontoplan(db_session)
    org = get_org(db_session)
    create_verifikation(db_session, org.id, dt.date(2026, 3, 1), SIE_INJEKTION, [
        {"konto_nummer": "5410", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    data = exporter.collect(db_session, org.id)
    sie = exporter.render_sie4(data, 2026)
    poster = [r for r in sie.splitlines() if r.startswith("#VER")]
    assert len(poster) == 1, "en injicerad radbrytning skapade en extra SIE-post"
    assert "Falsk verifikation" in sie   # texten finns kvar, men inuti textfältet


# ---------- SQL ----------
@pytest.mark.parametrize("nyttolast", [
    "'; DROP TABLE verifikationer; --",
    "1 OR 1=1",
    "\" OR \"\"=\"",
    "admin'--",
])
def test_sql_i_fritext_ar_bara_text(db_session, nyttolast):
    seed_kontoplan(db_session)
    org = get_org(db_session)
    v = create_verifikation(db_session, org.id, dt.date(2026, 3, 1), nyttolast, [
        {"konto_nummer": "5410", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    assert v.text == nyttolast
    # tabellen finns kvar och raden går att läsa tillbaka
    assert db_session.query(models.Verifikation).count() == 1


def test_sql_i_sokfalt_ger_inget_fel(app):
    c = TestClient(app, raise_server_exceptions=False)
    _login(c)
    for nyttolast in ["'; DROP TABLE konton; --", "%", "_", "1' OR '1'='1"]:
        r = c.get("/verifikationer", params={"q": nyttolast})
        assert r.status_code == 200
    assert c.get("/kontoplan").status_code == 200   # kontoplanen finns kvar


def test_alter_table_vagrar_manipulerade_identifierare():
    from app.db import _migrate_add_column, make_engine
    e = make_engine("sqlite://")
    with pytest.raises(ValueError):
        _migrate_add_column(e, "konton; DROP TABLE konton", "x", "INTEGER")
    with pytest.raises(ValueError):
        _migrate_add_column(e, "konton", "x", "INTEGER); DROP TABLE konton --")


# ---------- HTTP-huvuden ----------
def test_filnamn_kan_inte_injicera_huvuden():
    from app.underlag import svarshuvuden
    u = models.Underlag(organization_id=1, verifikation_id=1,
                        filnamn="kvitto\r\nSet-Cookie: admin=1.pdf",
                        lagringsnamn="1/a.pdf", media_typ="application/pdf",
                        storlek=1, sha256="x")
    # filnamnet sparas alltid sanerat, men även ett manipulerat värde i
    # databasen får inte kunna bryta ut ur huvudet
    huvuden = svarshuvuden(u)
    for v in huvuden.values():
        assert "\r" not in v and "\n" not in v
