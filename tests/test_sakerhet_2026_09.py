"""Regressionstester för säkerhetsgranskningen 2026-09-21.

Varje test motsvarar ett bekräftat fynd i docs/sakerhetsgranskning-2026-09-21.md.
De är skrivna som angreppet såg ut, så att ett fynd inte kan smyga tillbaka.
"""
import io
import re
import time

import pytest
from fastapi.testclient import TestClient

from app.main import MAX_AR, MAX_RADER, MIN_AR, create_app
from app.security import hash_password, verify_password


@pytest.fixture()
def app():
    return create_app("sqlite://")


@pytest.fixture()
def c(app):
    return TestClient(app, raise_server_exceptions=False)


def _tok(text):
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', text).group(1)


def _registrera(c, epost="a@example.se", org="A AB", losen="hemligt123"):
    r = c.post("/register", data={"accept_terms": "1", "email": epost, "password": losen,
                                  "org_name": org, "orgnr": "", "csrf_token": _tok(c.get("/register").text)},
               follow_redirects=False)
    assert r.status_code == 303, r.text[:200]


def _logga_in(c, epost, losen):
    c.cookies.clear()
    return c.post("/login", data={"email": epost, "password": losen,
                                  "csrf_token": _tok(c.get("/login").text)}, follow_redirects=False)


# ---------- DoS: formulärets radindex ----------
def test_gigantiskt_radindex_loopar_inte(c):
    """rad_<n>_konto satte loopens längd: ett fält kunde blockera servern i timmar."""
    _registrera(c)
    sida = c.get("/verifikationer/ny").text
    t0 = time.time()
    r = c.post("/verifikationer/ny", data={
        "csrf_token": _tok(sida), "datum": "2026-03-01", "text": "x",
        "rad_0_konto": "5410", "rad_0_debet": "100",
        "rad_1_konto": "1930", "rad_1_kredit": "100",
        "rad_9999999999_konto": "1930"}, follow_redirects=False)
    assert time.time() - t0 < 2.0, "indexet styr fortfarande arbetsmängden"
    assert r.status_code == 303


def test_radindex_med_tusen_siffror_ger_inget_500(c):
    _registrera(c)
    sida = c.get("/verifikationer/ny").text
    r = c.post("/verifikationer/ny", data={
        "csrf_token": _tok(sida), "datum": "2026-03-01", "text": "x",
        "rad_0_konto": "5410", "rad_0_debet": "100",
        "rad_1_konto": "1930", "rad_1_kredit": "100",
        "rad_" + "9" * 5000 + "_konto": "1930"}, follow_redirects=False)
    assert r.status_code == 303


def test_antal_rader_har_tak(c):
    _registrera(c)
    sida = c.get("/verifikationer/ny").text
    data = {"csrf_token": _tok(sida), "datum": "2026-03-01", "text": "många"}
    for i in range(MAX_RADER + 50):
        data[f"rad_{i}_konto"] = "5410"
        data[f"rad_{i}_debet"] = "1"
    data[f"rad_{MAX_RADER + 60}_konto"] = "1930"
    r = c.post("/verifikationer/ny", data=data, follow_redirects=False)
    assert r.status_code == 400          # obalanserad: bara debetrader
    # felmeddelandet räknar upp summan av de rader vi faktiskt läste in.
    # Med taket är det MAX_RADER rader à 1 krona, inte MAX_RADER + 50.
    assert f"{MAX_RADER},00" in r.text, "fler rader än taket lästes in"


# ---------- inloggning ----------
def test_inloggning_kraver_csrf(c):
    """Utan CSRF kan en angripare logga in offret på angriparens eget konto."""
    _registrera(c)
    c.cookies.clear()
    r = c.post("/login", data={"email": "a@example.se", "password": "hemligt123"},
               headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 400
    assert "bokfor_session" not in r.headers.get("set-cookie", "")


def test_spärren_stoppar_ratt_losenord_efter_manga_forsok(c):
    """Spärren kördes förut EFTER lösenordskontrollen och stoppade alltså inget."""
    _registrera(c, "offer@example.se", "Offer AB")
    for i in range(8):
        _logga_in(c, "offer@example.se", f"gissning{i}")
    r = _logga_in(c, "offer@example.se", "hemligt123")   # rätt lösenord
    assert r.status_code == 429
    assert "bokfor_session" not in r.headers.get("set-cookie", "")


def test_sparren_gar_inte_att_kringga_med_falskt_ip_huvud(c):
    """cf-connecting-ip litas bara på när BOKFOR_TRUSTED_IP_HEADER är satt."""
    _registrera(c, "offer2@example.se", "Offer2 AB")
    for i in range(12):
        c.cookies.clear()
        c.post("/login", data={"email": "offer2@example.se", "password": f"x{i}",
                               "csrf_token": _tok(c.get("/login").text)},
               headers={"cf-connecting-ip": f"10.0.0.{i}"}, follow_redirects=False)
    r = _logga_in(c, "offer2@example.se", "hemligt123")
    assert r.status_code == 429


def test_svarstiden_avslojar_inte_om_kontot_finns(c):
    """Okänd e-post hoppade förut över bcrypt: 4 ms mot 280 ms."""
    _registrera(c, "finns@example.se", "F AB")

    def matt(epost):
        tider = []
        for _ in range(3):
            c.cookies.clear()
            tok = _tok(c.get("/login").text)
            t0 = time.perf_counter()
            c.post("/login", data={"email": epost, "password": "fel-losenord",
                                   "csrf_token": tok}, follow_redirects=False)
            tider.append(time.perf_counter() - t0)
        return sorted(tider)[1]

    kand, okand = matt("finns@example.se"), matt("finnsinte@example.se")
    # samma storleksordning; tidigare skilde det 60 gånger
    assert 0.25 < kand / okand < 4.0, f"tidsskillnad {kand / okand:.1f}x"


def test_langt_losenord_fungerar(c):
    """bcrypt tar bara 72 bytes: längre lösenord gav 500 vid registrering."""
    langt = "Räksmörgås-med-extra-allt-" * 5          # > 72 bytes
    r = c.post("/register", data={"accept_terms": "1", "email": "lang@example.se",
                                  "password": langt, "org_name": "L AB", "orgnr": "",
                                  "csrf_token": _tok(c.get("/register").text)},
               follow_redirects=False)
    assert r.status_code == 303
    assert _logga_in(c, "lang@example.se", langt).status_code == 303


def test_hash_klarar_alla_langder():
    for losen in ["kort1234", "x" * 100, "åäö" * 50, "🙂" * 40]:
        h = hash_password(losen)
        assert verify_password(losen, h)
        assert not verify_password(losen + "x", h)


def test_gamla_hashar_fungerar_fortfarande():
    """Bytet till sha256-försteg får inte låsa ute befintliga användare."""
    import bcrypt
    gammal = bcrypt.hashpw(b"hemligt123", bcrypt.gensalt(rounds=4)).decode()
    assert verify_password("hemligt123", gammal)
    assert not verify_password("fel", gammal)


# ---------- orimliga parametrar ska ge 400, inte 500 ----------
@pytest.mark.parametrize("url", [
    "/rapporter?ar=9999", "/rapporter?ar=0", "/rapporter?ar=-5",
    "/moms?ar=9999", "/bokslut?ar=0", "/periodiseringar?ar=0",
    "/konton/99999999999999999999", "/verifikationer/99999999999999999999",
    "/rapporter?ar=99999999999999999999",
])
def test_orimliga_parametrar_ger_400(c, url):
    _registrera(c)
    r = c.get(url)
    assert r.status_code == 400, f"{url} gav {r.status_code}"


def test_rimliga_parametrar_slapps_igenom(c):
    _registrera(c)
    for url in ["/rapporter?ar=2026", "/bokslut?ar=2025", "/moms?ar=2026", "/konton?ar=2026"]:
        assert c.get(url).status_code == 200, url


def test_datum_utanfor_intervallet_vagras(c):
    _registrera(c)
    sida = c.get("/verifikationer/ny").text
    for datum in ["9999-12-31", "0001-01-01"]:
        r = c.post("/verifikationer/ny", data={
            "csrf_token": _tok(sida), "datum": datum, "text": "x",
            "rad_0_konto": "5410", "rad_0_debet": "100",
            "rad_1_konto": "1930", "rad_1_kredit": "100"}, follow_redirects=False)
        assert r.status_code == 400
        assert str(MIN_AR) in r.text and str(MAX_AR) in r.text


# ---------- informationsläckor ----------
def test_openapi_schemat_ar_avstangt(c):
    for url in ["/openapi.json", "/docs", "/redoc"]:
        assert c.get(url).status_code == 404


def test_annan_orgs_privata_konto_syns_inte_i_momsrutan(c, app):
    """Momsrutan svarade olika för konton som andra organisationer äger."""
    _registrera(c, "a@example.se", "A AB")
    c.post("/kontoplan", data={"nummer": "4999", "namn": "A hemligt",
                               "csrf_token": _tok(c.get("/kontoplan").text)}, follow_redirects=False)
    c2 = TestClient(app, raise_server_exceptions=False)
    _registrera(c2, "b@example.se", "B AB")
    assert c2.get("/org/momsruta?konto=4999&belopp=12500").json()["val"] == []
    assert c2.get("/org/momsruta?konto=4998&belopp=12500").json()["val"] == []


def test_felmeddelandet_avslojar_inte_annan_orgs_konto(c, app):
    _registrera(c, "a2@example.se", "A2 AB")
    c.post("/kontoplan", data={"nummer": "4997", "namn": "A hemligt",
                               "csrf_token": _tok(c.get("/kontoplan").text)}, follow_redirects=False)
    c2 = TestClient(app, raise_server_exceptions=False)
    _registrera(c2, "b2@example.se", "B2 AB")
    sida = c2.get("/verifikationer/ny").text
    svar = []
    for konto in ("4997", "4996"):
        r = c2.post("/verifikationer/ny", data={
            "csrf_token": _tok(sida), "datum": "2026-03-01", "text": "x",
            "rad_0_konto": konto, "rad_0_debet": "125", "rad_0_moms": "25", "rad_0_brutto": "1",
            "rad_1_konto": "1930", "rad_1_kredit": "125"}, follow_redirects=False)
        svar.append(re.sub(r"499[67]", "KONTO", r.text))
    assert svar[0] == svar[1], "svaren skiljer sig åt för ett konto som finns hos någon annan"


def test_egna_konton_har_tak(c):
    """Utan tak kunde ett konto lägga beslag på kontonummer som andra behöver."""
    from app.main import MAX_EGNA_KONTON
    _registrera(c)
    tok = _tok(c.get("/kontoplan").text)
    sista = None
    for n in range(4900, 4900 + MAX_EGNA_KONTON + 5):
        sista = c.post("/kontoplan", data={"nummer": str(n), "namn": f"eget {n}",
                                           "csrf_token": tok}, follow_redirects=False)
    assert "konto_for_manga" in sista.headers["location"]


# ---------- svarsrubriker ----------
def test_exporter_cachas_inte(c):
    _registrera(c)
    for url in ["/org/export/sie4", "/org/export/csv", "/org/export/json", "/org/suggest?text=x"]:
        r = c.get(url)
        assert "no-store" in r.headers.get("cache-control", ""), url


def test_statiska_filer_far_cachas(c):
    r = c.get("/static/style.css")
    assert r.status_code == 200 and "max-age" in r.headers.get("cache-control", "")


def test_sakerhetsrubriker_pa_varje_sida(c):
    _registrera(c)
    r = c.get("/dashboard")
    csp = r.headers["content-security-policy"]
    assert "base-uri 'self'" in csp and "object-src 'none'" in csp
    assert "nonce-" not in csp          # nonce:n användes aldrig av någon mall
    assert r.headers["x-frame-options"] == "DENY"
    assert "geolocation=()" in r.headers["permissions-policy"]


# ---------- import: tak och avkodning ----------
def test_sie_import_avkodar_utf8_ratt():
    """cp437 provades först och kan aldrig misslyckas: 'Möbler' blev 'M├╢bler'."""
    from app.sieimport import _decode
    assert "Möbler" in _decode('#VER A 1 20260101 "Möbler"'.encode("utf-8"))
    assert "Möbler" in _decode('#VER A 1 20260101 "Möbler"'.encode("cp437"))
    assert "Möbler" in _decode('﻿#VER A 1 20260101 "Möbler"'.encode("utf-8"))


def test_sie_ver_rad_med_lang_blankradda_backtrackar_inte():
    """re.sub(r'\\s+\\d{8}\\s*$') tog 60 sekunder på 80 kB blanksteg."""
    from app.sieimport import parse_sie4
    text = "#FLAGGA 0\n#VER A 1 20260101 X" + " " * 80_000 + "Y\n{\n}\n"
    t0 = time.time()
    try:
        parse_sie4(text)
    except ValueError:
        pass
    assert time.time() - t0 < 1.0


def test_sie_import_har_tak_for_antal_verifikationer():
    from app.sieimport import MAX_VERIFIKATIONER, parse_sie4
    rader = "".join(f'#VER A {i} 20260101 "x"\n{{\n#TRANS 1930 {{}} 1.00\n#TRANS 3001 {{}} -1.00\n}}\n'
                    for i in range(1, MAX_VERIFIKATIONER + 100))
    with pytest.raises(ValueError, match="fler än"):
        parse_sie4("#FLAGGA 0\n" + rader)


def test_bankimport_har_radtak_och_beloppsgrans(db_session):
    from app.bankimport import MAX_BANKRADER, import_bank_rows
    import datetime as dt
    rader = [{"source": "t", "kontonamn": "k", "trans_datum": dt.date(2026, 1, 1),
              "text": "x", "amount_ore": 100, "balance_ore": 100}] * (MAX_BANKRADER + 1)
    with pytest.raises(ValueError, match="fler än"):
        import_bank_rows(db_session, 1, rader)
    orimligt = [{"source": "t", "kontonamn": "k", "trans_datum": dt.date(2026, 1, 1),
                 "text": "x", "amount_ore": 10**18, "balance_ore": 1}]
    with pytest.raises(ValueError, match="Orimligt belopp"):
        import_bank_rows(db_session, 1, orimligt)


def test_xlsx_med_pahittad_maxrad_spranger_inte_minnet():
    """Ett 1,5 kB ark kunde deklarera radnummer 200 000 000 och ta 4 GB minne."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   'spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
                   '2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   '<sheet name="Blad1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
                   '2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml",
                   '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Reskontradatum</t></is></c></row>'
                   '<row r="50000000"><c r="A50000000" t="inlineStr"><is><t>x</t></is></c></row>'
                   '</sheetData></worksheet>')
    from app.bankimport import parse_handelsbanken_xlsx
    t0 = time.time()
    rader = parse_handelsbanken_xlsx(buf.getvalue())
    assert time.time() - t0 < 10.0, "arket materialiserades upp till deklarerad maxrad"
    assert len(rader) < 1000


# ---------- förslagsmotorn ----------
def test_forslag_laser_inte_hela_huvudboken(db_session):
    """/org/suggest anropas per tangenttryckning och läste hela liggaren."""
    import datetime as dt

    from app import smart
    from app.services import create_verifikation
    from tests.helpers import get_org, seed_kontoplan
    seed_kontoplan(db_session)
    org = get_org(db_session)
    for i in range(60):
        create_verifikation(db_session, org.id, dt.date(2026, 3, 1), f"telia faktura {i}", [
            {"konto_nummer": "6212", "debet": "100", "kredit": ""},
            {"konto_nummer": "1930", "debet": "", "kredit": "100"},
        ])
    assert smart.MAX_HISTORIK <= 1000
    t0 = time.time()
    f = smart.forslag(db_session, org.id, "telia")
    assert time.time() - t0 < 1.0
    assert any(s["konto"] == 6212 for s in f)
