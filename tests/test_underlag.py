"""Verifikationsunderlag: funktion och angreppsyta.

Uppladdning är den farligaste vägen in i systemet. Testerna nedan är skrivna
som angrepp: SVG med skript, PHP-skal med .jpg-ändelse, sökvägar i filnamnet,
nollbytes, jättefiler, och försök att läsa eller radera en annan
organisations underlag.
"""
import io
import os

import pytest
from fastapi.testclient import TestClient

from app import models, underlag as U
from app.main import create_app
from app.services import ValidationError, create_verifikation, sparra_ar

# minsta giltiga filer per typ (magiska bytes + lite innehåll)
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 40)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 40 + b"\xff\xd9"
WEBP = b"RIFF" + (60).to_bytes(4, "little") + b"WEBPVP8 " + b"\x00" * 40

SVG_XSS = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(document.cookie)</script></svg>'
HTML = b"<!doctype html><html><script>fetch('/api')</script></html>"
PHP = b"<?php system($_GET['c']); ?>"
ELF = b"\x7fELF\x02\x01\x01" + b"\x00" * 40


@pytest.fixture
def klient(tmp_path, monkeypatch):
    # rot() läser env vid varje anrop, så uppladdningarna hamnar i tmp_path
    monkeypatch.setenv("BOKFOR_UNDERLAG_DIR", str(tmp_path / "underlag"))
    app = create_app(f"sqlite:///{tmp_path / 'test.db'}")
    with TestClient(app) as c:
        c.db_url = f"sqlite:///{tmp_path / 'test.db'}"
        yield c


def _csrf(text: str) -> str:
    import re
    m = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert m, "ingen csrf-token i sidan"
    return m.group(1)


def _registrera(c, epost="a@example.se", org="Test AB"):
    tok = _csrf(c.get("/register").text)
    r = c.post("/register", data={"org_name": org, "email": epost, "password": "hemligt123",
                                  "orgnr": "", "accept_terms": "1", "csrf_token": tok},
               follow_redirects=False)
    assert r.status_code == 303, r.text[:300]


def _boka(c) -> int:
    """Bokför en verifikation via UI:t och returnerar dess id."""
    sida = c.get("/verifikationer/ny").text
    r = c.post("/verifikationer/ny", data={
        "csrf_token": _csrf(sida), "datum": "2026-03-01", "text": "Kvittotest",
        "rad_0_konto": "5410", "rad_0_debet": "100",
        "rad_1_konto": "1930", "rad_1_kredit": "100"}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    lista = c.get("/verifikationer").text
    import re
    return max(int(m) for m in re.findall(r'/verifikationer/(\d+)"', lista))


def _ladda_upp(c, vid, namn, data, falt="underlag_fil"):
    sida = c.get(f"/verifikationer/{vid}").text
    return c.post(f"/verifikationer/{vid}/underlag",
                  data={"csrf_token": _csrf(sida)},
                  files={falt: (namn, io.BytesIO(data), "application/octet-stream")},
                  follow_redirects=False)


# ---------- sniffning: innehållet avgör, inte namnet ----------
@pytest.mark.parametrize("raw,typ", [(PDF, "application/pdf"), (PNG, "image/png"),
                                     (JPEG, "image/jpeg"), (WEBP, "image/webp")])
def test_sniffa_kanner_igen_tillatna_typer(raw, typ):
    assert U.sniffa(raw) == typ


@pytest.mark.parametrize("raw", [SVG_XSS, HTML, PHP, ELF, b"", b"nej", b"GIF89a" + b"\x00" * 20])
def test_sniffa_vagrar_allt_annat(raw):
    assert U.sniffa(raw) is None


# ---------- filnamnssanering ----------
@pytest.mark.parametrize("in_namn,forbjudet", [
    ("../../../../etc/passwd", "/"),
    (r"..\..\windows\system32\config", "\\"),
    ("kvitto\x00.png", "\x00"),
    ("kvitto\r\nSet-Cookie: a=b", "\n"),
    ("<script>alert(1)</script>.pdf", "<"),
    ('kvitto";rm -rf /.pdf', '"'),
])
def test_filnamn_saneras(in_namn, forbjudet):
    ut = U.sakert_filnamn(in_namn)
    assert forbjudet not in ut
    assert ut and ut == ut.strip()


def test_filnamn_behaller_svenska_tecken_och_kortas():
    assert U.sakert_filnamn("Räkning från Åsa (feb).pdf") == "Räkning från Åsa (feb).pdf"
    langt = U.sakert_filnamn("a" * 500 + ".pdf")
    assert len(langt) <= U.MAX_FILNAMN and langt.endswith(".pdf")
    assert U.sakert_filnamn("...") == "underlag"
    assert U.sakert_filnamn("") == "underlag"


# ---------- uppladdning via UI ----------
def test_uppladdning_sparas_och_kan_hamtas(klient):
    _registrera(klient)
    vid = _boka(klient)
    r = _ladda_upp(klient, vid, "kvitto.png", PNG)
    assert r.status_code == 303 and "underlag_sparat" in r.headers["location"]

    sida = klient.get(f"/verifikationer/{vid}").text
    assert "kvitto.png" in sida
    import re
    uid = int(re.search(r"/underlag/(\d+)", sida).group(1))

    svar = klient.get(f"/underlag/{uid}")
    assert svar.status_code == 200
    assert svar.content == PNG
    assert svar.headers["content-type"].startswith("image/png")
    assert svar.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in svar.headers["content-security-policy"]
    assert svar.headers["content-disposition"].startswith("inline")


def test_pdf_serveras_som_nedladdning_inte_inline(klient):
    _registrera(klient)
    vid = _boka(klient)
    _ladda_upp(klient, vid, "faktura.pdf", PDF)
    import re
    uid = int(re.search(r"/underlag/(\d+)", klient.get(f"/verifikationer/{vid}").text).group(1))
    svar = klient.get(f"/underlag/{uid}")
    # en PDF kan innehålla JavaScript: den ska laddas ner, inte renderas i sidan
    assert svar.headers["content-disposition"].startswith("attachment")


@pytest.mark.parametrize("namn,data", [
    ("kvitto.svg", SVG_XSS),
    ("kvitto.png", SVG_XSS),      # rätt ändelse, fel innehåll
    ("kvitto.jpg", PHP),
    ("kvitto.pdf", HTML),
    ("kvitto.png", ELF),
])
def test_farliga_filer_vagras(klient, namn, data):
    _registrera(klient)
    vid = _boka(klient)
    r = _ladda_upp(klient, vid, namn, data)
    assert r.status_code == 303 and "fel=" in r.headers["location"]
    assert "underlag_sparat" not in r.headers["location"]
    assert klient.get(f"/verifikationer/{vid}").text.count("/underlag/") == 0


def test_filnamn_med_sokvag_blir_inte_sokvag_pa_disk(klient, tmp_path):
    _registrera(klient)
    vid = _boka(klient)
    r = _ladda_upp(klient, vid, "../../../../tmp/agare.png", PNG)
    assert r.status_code == 303 and "underlag_sparat" in r.headers["location"]
    rot = tmp_path / "underlag"
    filer = [p for p in rot.rglob("*") if p.is_file()]
    assert len(filer) == 1
    # namnet på disk är slumpat, ligger under roten och har vår ändelse
    assert filer[0].is_relative_to(rot)
    assert filer[0].suffix == ".png"
    assert "agare" not in filer[0].name
    assert not (tmp_path / "tmp" / "agare.png").exists()


def test_for_stor_fil_vagras_utan_att_sparas(klient, tmp_path):
    _registrera(klient)
    vid = _boka(klient)
    stor = PNG + b"\x00" * (U.MAX_BYTES + 1)
    r = _ladda_upp(klient, vid, "stor.png", stor)
    assert r.status_code == 303 and "underlag_sparat" not in r.headers["location"]
    assert not list((tmp_path / "underlag").rglob("*.png"))


def test_samma_fil_tva_ganger_vagras(klient):
    _registrera(klient)
    vid = _boka(klient)
    assert "underlag_sparat" in _ladda_upp(klient, vid, "a.png", PNG).headers["location"]
    r = _ladda_upp(klient, vid, "a-kopia.png", PNG)
    assert "fel=" in r.headers["location"]


def test_uppladdning_utan_csrf_vagras(klient):
    _registrera(klient)
    vid = _boka(klient)
    r = klient.post(f"/verifikationer/{vid}/underlag", data={"csrf_token": "fel"},
                    files={"underlag_fil": ("a.png", io.BytesIO(PNG), "image/png")},
                    follow_redirects=False)
    assert r.status_code == 303 and "msg=csrf" in r.headers["location"]


# ---------- isolering mellan organisationer ----------
def test_annan_organisation_kan_inte_lasa_eller_radera(klient):
    _registrera(klient, "a@example.se", "A AB")
    vid = _boka(klient)
    _ladda_upp(klient, vid, "hemligt.png", PNG)
    import re
    uid = int(re.search(r"/underlag/(\d+)", klient.get(f"/verifikationer/{vid}").text).group(1))
    klient.post("/logout", data={"csrf_token": _csrf(klient.get("/dashboard").text)},
                follow_redirects=False)

    _registrera(klient, "b@example.se", "B AB")
    assert klient.get(f"/underlag/{uid}").status_code == 404
    sida = klient.get("/dashboard").text
    r = klient.post(f"/underlag/{uid}/ta-bort", data={"csrf_token": _csrf(sida)},
                    follow_redirects=False)
    assert r.status_code == 404


def test_utloggad_kommer_inte_at_underlag(klient):
    _registrera(klient)
    vid = _boka(klient)
    _ladda_upp(klient, vid, "kvitto.png", PNG)
    import re
    uid = int(re.search(r"/underlag/(\d+)", klient.get(f"/verifikationer/{vid}").text).group(1))
    klient.cookies.clear()
    r = klient.get(f"/underlag/{uid}", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403)


# ---------- borttagning och låsta år ----------
def test_borttagning_raderar_filen(klient, tmp_path):
    _registrera(klient)
    vid = _boka(klient)
    _ladda_upp(klient, vid, "kvitto.png", PNG)
    import re
    sida = klient.get(f"/verifikationer/{vid}").text
    uid = int(re.search(r"/underlag/(\d+)", sida).group(1))
    assert len(list((tmp_path / "underlag").rglob("*.png"))) == 1
    r = klient.post(f"/underlag/{uid}/ta-bort", data={"csrf_token": _csrf(sida)},
                    follow_redirects=False)
    assert r.status_code == 303 and "underlag_borttaget" in r.headers["location"]
    assert not list((tmp_path / "underlag").rglob("*.png"))
    assert klient.get(f"/underlag/{uid}").status_code == 404


def test_last_ar_blockerar_uppladdning_och_borttagning(klient):
    _registrera(klient)
    vid = _boka(klient)
    _ladda_upp(klient, vid, "kvitto.png", PNG)
    import re
    sida = klient.get(f"/verifikationer/{vid}").text
    uid = int(re.search(r"/underlag/(\d+)", sida).group(1))

    # lås året direkt i databasen (bokslutsvägen har egna krav)
    from app.db import make_engine, make_session_factory
    db = make_session_factory(make_engine(klient.db_url))()
    sparra_ar(db, 1, 2026)
    db.close()

    r = _ladda_upp(klient, vid, "till.png", JPEG)
    assert "underlag_sparat" not in r.headers["location"]
    sida = klient.get(f"/verifikationer/{vid}").text
    assert "låst" in sida
    r = klient.post(f"/underlag/{uid}/ta-bort", data={"csrf_token": _csrf(sida)},
                    follow_redirects=False)
    assert "underlag_borttaget" not in r.headers["location"]


# ---------- tjänstelagret ----------
def test_sokvag_vagrar_traversering(tmp_path, monkeypatch):
    monkeypatch.setenv("BOKFOR_UNDERLAG_DIR", str(tmp_path))
    u = models.Underlag(organization_id=1, verifikation_id=1, filnamn="a.png",
                        lagringsnamn="../../etc/passwd", media_typ="image/png",
                        storlek=1, sha256="x")
    with pytest.raises(ValidationError):
        U.sokvag(u)


def test_saknar_underlag_listar_verifikationer_utan_kvitto(db_session):
    from tests.helpers import get_org, seed_kontoplan
    seed_kontoplan(db_session)
    org = get_org(db_session)
    create_verifikation(db_session, org.id, __import__("datetime").date(2026, 2, 1), "Utan kvitto", [
        {"konto_nummer": "5410", "debet": "100", "kredit": ""},
        {"konto_nummer": "1930", "debet": "", "kredit": "100"},
    ])
    utan = U.saknar_underlag(db_session, org.id, 2026)
    assert len(utan) == 1 and utan[0].text == "Utan kvitto"
