"""Konto och säkerhet: e-postverifiering, lösenordsbyte, återställning,
tvåfaktor, sessioner, medlemmar med roller och ändringslogg.

Testerna är skrivna både som funktion (flödet fungerar) och som angrepp
(flödet går inte att missbruka).
"""
import datetime as dt
import re
import time

import pytest
from fastapi.testclient import TestClient

from app import konto, logg, mail, models, tvafaktor
from app.main import create_app


# ---------------------------------------------------------------- hjälpare
@pytest.fixture()
def app():
    mail.UTKORG.clear()
    return create_app("sqlite://")


def klient(app):
    return TestClient(app, raise_server_exceptions=False)


def _tok(text):
    m = re.search(r'name="csrf_token" value="([0-9a-f]+)"', text)
    assert m, "ingen csrf-token på sidan"
    return m.group(1)


def registrera(c, epost="agare@example.se", org="Ägarbolaget AB", losen="hemligt-losen-1"):
    r = c.post("/register", data={"accept_terms": "1", "email": epost, "password": losen,
                                  "org_name": org, "orgnr": "", "csrf_token": _tok(c.get("/register").text)},
               follow_redirects=False)
    assert r.status_code == 303, r.text[:300]


def logga_in(c, epost, losen):
    c.cookies.clear()
    return c.post("/login", data={"email": epost, "password": losen,
                                  "csrf_token": _tok(c.get("/login").text)}, follow_redirects=False)


def senaste_lank(till: str, sokvag: str) -> str:
    """Sista länken i utkorgen till adressen som börjar med sokvag (t.ex. /verifiera/)."""
    for brev in reversed(mail.UTKORG):
        if brev["till"] == till:
            m = re.search(r"https?://[^/\s]+(" + re.escape(sokvag) + r"[A-Za-z0-9_\-]+)", brev["text"])
            if m:
                return m.group(1)
    raise AssertionError(f"ingen {sokvag}-länk till {till}")


def db_av(app):
    """En egen databassession mot appens motor (för att titta i tabellerna)."""
    dep = next(r for r in app.dependency_overrides) if app.dependency_overrides else None  # noqa
    for route in app.routes:
        for d in getattr(getattr(route, "dependant", None), "dependencies", []):
            if d.call.__name__ == "get_db":
                return next(d.call())
    raise AssertionError("hittar inte get_db")


def sida_csrf(c, url="/konto/sakerhet"):
    return _tok(c.get(url).text)


# ================================================================ e-post
def test_registrering_skickar_verifieringslank_och_visar_banderoll(app):
    c = klient(app)
    registrera(c)
    assert any(b["till"] == "agare@example.se" and "/verifiera/" in b["text"] for b in mail.UTKORG)
    assert "Bekräfta din e-postadress" in c.get("/dashboard").text


def test_verifieringslanken_bekraftar_och_ar_engangs(app):
    c = klient(app)
    registrera(c)
    lank = senaste_lank("agare@example.se", "/verifiera/")
    r = c.get(lank)
    assert r.status_code == 200 and "bekräftad" in r.text
    assert "Bekräfta din e-postadress" not in c.get("/dashboard").text
    assert c.get(lank).status_code == 400          # andra gången


def test_lankar_bygger_pa_konfigurerad_adress_inte_host_huvudet(app):
    """Host-huvudet får aldrig styra länken i brevet (förgiftad återställning)."""
    c = klient(app)
    registrera(c, "offer@example.se")
    c.cookies.clear()
    tok = _tok(c.get("/glomt-losenord").text)
    c.post("/glomt-losenord", data={"email": "offer@example.se", "csrf_token": tok},
           headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"})
    brev = [b for b in mail.UTKORG if "Återställ" in b["amne"]][-1]
    assert "evil.example" not in brev["text"]
    assert "http://localhost:8000/aterstall/" in brev["text"]


def test_sidor_med_token_laddar_inte_analys_och_skickar_ingen_referer(app):
    c = klient(app)
    registrera(c)
    r = c.get(senaste_lank("agare@example.se", "/verifiera/"))
    assert "analytics.vhsgreed.win/script.js" not in r.text
    assert r.headers["referrer-policy"] == "no-referrer"


def test_omsandning_har_tak(app):
    c = klient(app)
    registrera(c)          # 1 brev
    for _ in range(5):
        c.post("/konto/verifiera/skicka-igen", data={"csrf_token": sida_csrf(c)})
    antal = sum(1 for b in mail.UTKORG if b["till"] == "agare@example.se" and "/verifiera/" in b["text"])
    assert antal == konto.MAX_MAIL_PER_TIMME


# ================================================================ lösenord
def test_byta_losenord_kraver_nuvarande(app):
    c = klient(app)
    registrera(c)
    r = c.post("/konto/losenord", data={"csrf_token": sida_csrf(c), "nuvarande": "fel",
                                        "nytt": "ett-nytt-losenord", "nytt_igen": "ett-nytt-losenord"})
    assert r.status_code == 400 and "stämmer inte" in r.text
    assert logga_in(c, "agare@example.se", "hemligt-losen-1").status_code == 303


def test_byta_losenord_loggar_ut_andra_sessioner(app):
    a, b = klient(app), klient(app)
    registrera(a)
    assert logga_in(b, "agare@example.se", "hemligt-losen-1").status_code == 303
    assert b.get("/dashboard").status_code == 200
    r = a.post("/konto/losenord", data={"csrf_token": sida_csrf(a), "nuvarande": "hemligt-losen-1",
                                        "nytt": "ett-nytt-losenord", "nytt_igen": "ett-nytt-losenord"},
               follow_redirects=False)
    assert r.status_code == 303
    assert a.get("/dashboard").status_code == 200                       # denna session lever
    assert b.get("/dashboard", follow_redirects=False).status_code == 303  # den andra är utloggad
    assert logga_in(b, "agare@example.se", "ett-nytt-losenord").status_code == 303
    assert any("har ändrats" in x["amne"] for x in mail.UTKORG)


@pytest.mark.parametrize("nytt,fel", [("kort", "minst"), ("12345678", "vanligt"),
                                      ("agare@example.se", "e-postadressen")])
def test_svaga_losenord_vagras(app, nytt, fel):
    c = klient(app)
    registrera(c)
    r = c.post("/konto/losenord", data={"csrf_token": sida_csrf(c), "nuvarande": "hemligt-losen-1",
                                        "nytt": nytt, "nytt_igen": nytt})
    assert r.status_code == 400 and fel in r.text


def test_glomt_losenord_avslojar_inte_om_kontot_finns(app):
    c = klient(app)
    registrera(c, "finns@example.se")
    c.cookies.clear()
    svar = []
    for epost in ("finns@example.se", "finnsinte@example.se"):
        r = c.post("/glomt-losenord", data={"email": epost, "csrf_token": _tok(c.get("/glomt-losenord").text)})
        svar.append((r.status_code, re.sub(r'value="[0-9a-f]+"', "", r.text)))
    assert svar[0] == svar[1]
    assert [b["till"] for b in mail.UTKORG if "Återställ" in b["amne"]] == ["finns@example.se"]


def test_aterstallning_hela_flodet(app):
    a, angripare = klient(app), klient(app)
    registrera(a, "offer@example.se")
    assert logga_in(angripare, "offer@example.se", "hemligt-losen-1").status_code == 303
    a.cookies.clear()
    a.post("/glomt-losenord", data={"email": "offer@example.se",
                                    "csrf_token": _tok(a.get("/glomt-losenord").text)})
    lank = senaste_lank("offer@example.se", "/aterstall/")
    sida = a.get(lank)
    assert sida.status_code == 200
    r = a.post(lank, data={"csrf_token": _tok(sida.text), "nytt": "helt-nytt-losen", "nytt_igen": "helt-nytt-losen"})
    assert r.status_code == 200 and "ändrat" in r.text
    # alla sessioner, även angriparens, är utloggade
    assert angripare.get("/dashboard", follow_redirects=False).status_code == 303
    assert logga_in(a, "offer@example.se", "hemligt-losen-1").status_code == 401
    assert logga_in(a, "offer@example.se", "helt-nytt-losen").status_code == 303
    # länken fungerar bara en gång
    assert a.get(lank).status_code == 400


def test_aterstallningslank_gar_ut(app):
    c = klient(app)
    registrera(c, "gammal@example.se")
    db = db_av(app)
    user = db.query(models.User).filter_by(email="gammal@example.se").one()
    raw = konto.skapa_engangstoken(db, user, "aterstall", dt.timedelta(hours=1))
    t = db.query(models.EngangsToken).filter_by(user_id=user.id, syfte="aterstall").one()
    t.giltig_till = konto.nu() - dt.timedelta(seconds=1)
    db.commit()
    assert c.get(f"/aterstall/{raw}").status_code == 400


def test_token_lagras_bara_som_hash(app):
    c = klient(app)
    registrera(c)
    raw = senaste_lank("agare@example.se", "/verifiera/").rsplit("/", 1)[1]
    db = db_av(app)
    lagrat = [t.token_hash for t in db.query(models.EngangsToken).all()]
    assert raw not in lagrat and all(len(h) == 64 for h in lagrat)


def test_glomt_losenord_har_spärr_per_ip(app):
    c = klient(app)
    koder = []
    for i in range(14):
        r = c.post("/glomt-losenord", data={"email": f"x{i}@example.se",
                                            "csrf_token": _tok(c.get("/glomt-losenord").text)})
        koder.append(r.status_code)
    assert 429 in koder


# ================================================================ tvåfaktor
def _aktivera_2fa(c, app, epost="agare@example.se"):
    r = c.post("/konto/2fa/paborja", data={"csrf_token": sida_csrf(c)}, follow_redirects=False)
    assert r.headers["location"] == "/konto/2fa/aktivera"
    sida = c.get("/konto/2fa/aktivera")
    hemlighet = re.search(r'class="hemlighet">([A-Z2-7 ]+)<', sida.text).group(1).replace(" ", "")
    kod = tvafaktor.kod_for_steg(hemlighet, tvafaktor.aktuellt_steg())
    r = c.post("/konto/2fa/aktivera", data={"csrf_token": _tok(sida.text), "kod": kod})
    assert r.status_code == 200 and "återställningskoder" in r.text.lower()
    koder = re.findall(r"<li>([0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4})</li>", r.text)
    assert len(koder) == tvafaktor.ANTAL_ATERSTALLNINGSKODER
    return hemlighet, koder


def _nasta_kod(hemlighet, forskjutning=1):
    """Koden för nästa steg: den nuvarande är redan förbrukad (återspelningsskydd)."""
    return tvafaktor.kod_for_steg(hemlighet, tvafaktor.aktuellt_steg() + forskjutning)


def test_tvafaktor_kravs_vid_inloggning(app):
    c = klient(app)
    registrera(c)
    hemlighet, _ = _aktivera_2fa(c, app)
    r = logga_in(c, "agare@example.se", "hemligt-losen-1")
    assert r.headers["location"] == "/login/2fa"
    # utan kod kommer man inte åt något
    assert c.get("/dashboard", follow_redirects=False).headers["location"] == "/login/2fa"
    assert c.get("/org/export/json", follow_redirects=False).status_code == 303
    r = c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": _nasta_kod(hemlighet)},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    assert c.get("/dashboard").status_code == 200


def test_samma_kod_fungerar_inte_tva_ganger(app):
    c = klient(app)
    registrera(c)
    hemlighet, _ = _aktivera_2fa(c, app)
    kod = _nasta_kod(hemlighet)
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    assert c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": kod},
                  follow_redirects=False).status_code == 303
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    r = c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": kod},
               follow_redirects=False)
    assert r.status_code == 401


def test_sessionen_byts_efter_tvafaktor(app):
    """Den halvfärdiga sessionen får inte bli den inloggade (session fixation)."""
    c = klient(app)
    registrera(c)
    hemlighet, _ = _aktivera_2fa(c, app)
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    fore = c.cookies.get("bokfor_session")
    c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": _nasta_kod(hemlighet)})
    assert c.cookies.get("bokfor_session") != fore
    # den gamla kakan fungerar inte
    gammal = klient(app)
    gammal.cookies.set("bokfor_session", fore)
    assert gammal.get("/dashboard", follow_redirects=False).status_code == 303


def test_fem_fel_koder_kastar_ut(app):
    c = klient(app)
    registrera(c)
    _aktivera_2fa(c, app)
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    for _ in range(konto.MAX_TVAFAKTOR_FORSOK):
        r = c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": "000000"},
                   follow_redirects=False)
    assert r.status_code == 303 and "tvafaktor_sparrad" in r.headers["location"]
    assert c.get("/login/2fa", follow_redirects=False).headers["location"] == "/login"


def test_aterstallningskod_fungerar_en_gang(app):
    c = klient(app)
    registrera(c)
    _, koder = _aktivera_2fa(c, app)
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    r = c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": koder[0].upper()},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    r = c.post("/login/2fa", data={"csrf_token": _tok(c.get("/login/2fa").text), "kod": koder[0]},
               follow_redirects=False)
    assert r.status_code == 401


def test_hemligheten_lagras_krypterad(app):
    c = klient(app)
    registrera(c)
    hemlighet, koder = _aktivera_2fa(c, app)
    db = db_av(app)
    u = db.query(models.User).filter_by(email="agare@example.se").one()
    assert hemlighet not in (u.totp_hemlighet or "")
    assert u.totp_hemlighet.startswith("v1:")
    lagrade = [k.kod_hash for k in db.query(models.Aterstallningskod).all()]
    assert not any(k in lagrade for k in koder)


def test_avaktivera_kraver_losenord_och_kod(app):
    c = klient(app)
    registrera(c)
    hemlighet, _ = _aktivera_2fa(c, app)
    r = c.post("/konto/2fa/avaktivera", data={"csrf_token": sida_csrf(c), "losenord": "fel",
                                             "kod": _nasta_kod(hemlighet)})
    assert r.status_code == 400
    r = c.post("/konto/2fa/avaktivera", data={"csrf_token": sida_csrf(c), "losenord": "hemligt-losen-1",
                                             "kod": "123456"})
    assert r.status_code == 400
    r = c.post("/konto/2fa/avaktivera", data={"csrf_token": sida_csrf(c), "losenord": "hemligt-losen-1",
                                             "kod": _nasta_kod(hemlighet)}, follow_redirects=False)
    assert r.status_code == 303
    assert logga_in(c, "agare@example.se", "hemligt-losen-1").headers["location"] == "/dashboard"


def test_aktivering_loggar_ut_andra_sessioner(app):
    a, b = klient(app), klient(app)
    registrera(a)
    logga_in(b, "agare@example.se", "hemligt-losen-1")
    _aktivera_2fa(a, app)
    assert b.get("/dashboard", follow_redirects=False).status_code == 303


def test_qr_koden_innehaller_ingen_text_fran_anvandaren():
    """QR-SVG:n renderas med |safe; den får bara innehålla ritdata."""
    svg = tvafaktor.qr_svg(tvafaktor.otpauth_uri("JBSWY3DPEHPK3PXP", '<script>alert(1)</script>@x.se'))
    assert "<script" not in svg and "alert" not in svg and "<text" not in svg


# ================================================================ sessioner
def test_logga_ut_alla_andra(app):
    a, b, c2 = klient(app), klient(app), klient(app)
    registrera(a)
    logga_in(b, "agare@example.se", "hemligt-losen-1")
    logga_in(c2, "agare@example.se", "hemligt-losen-1")
    assert a.get("/konto/sakerhet").text.count("Logga ut</button>") >= 2
    a.post("/konto/sessioner/avsluta-ovriga", data={"csrf_token": sida_csrf(a)})
    assert a.get("/dashboard").status_code == 200
    for x in (b, c2):
        assert x.get("/dashboard", follow_redirects=False).status_code == 303


def test_sessionens_hemliga_id_visas_aldrig(app):
    c = klient(app)
    registrera(c)
    db = db_av(app)
    sid = db.query(models.LoginSession).first().sid
    assert sid not in c.get("/konto/sakerhet").text


def test_utgangen_session_avvisas_pa_servern(app):
    c = klient(app)
    registrera(c)
    db = db_av(app)
    s = db.query(models.LoginSession).first()
    s.created_at = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(days=30)
    db.commit()
    assert c.get("/dashboard", follow_redirects=False).status_code == 303


# ================================================================ medlemmar och roller
def _verifiera(c, epost):
    c.get(senaste_lank(epost, "/verifiera/"))


def _bjud_in(agare, epost, roll):
    r = agare.post("/org/medlemmar/bjud-in", data={"csrf_token": sida_csrf(agare, "/org/medlemmar"),
                                                   "email": epost, "roll": roll}, follow_redirects=False)
    assert r.status_code == 303, r.text[:400]
    return senaste_lank(epost, "/inbjudan/")


def _gå_med_som_ny(c, lank, losen="medlem-losen-1"):
    sida = c.get(lank)
    r = c.post(lank, data={"csrf_token": _tok(sida.text), "losenord": losen, "losenord_igen": losen},
               follow_redirects=False)
    assert r.status_code == 303, r.text[:400]


@pytest.fixture()
def foretag(app):
    """Ett företag med en ägare, en bokförare och en läsbehörig."""
    agare = klient(app)
    registrera(agare)
    _verifiera(agare, "agare@example.se")
    bokf, las = klient(app), klient(app)
    _gå_med_som_ny(bokf, _bjud_in(agare, "bokf@example.se", "bokforare"))
    _gå_med_som_ny(las, _bjud_in(agare, "revisor@example.se", "las"))
    return agare, bokf, las


def _boka(c, text="test"):
    sida = c.get("/verifikationer/ny").text
    return c.post("/verifikationer/ny", data={
        "csrf_token": _tok(sida), "datum": "2026-03-01", "text": text,
        "rad_0_konto": "5410", "rad_0_debet": "100", "rad_1_konto": "1930", "rad_1_kredit": "100"},
        follow_redirects=False)


def test_inbjudna_ser_samma_bokforing(foretag):
    agare, bokf, las = foretag
    assert _boka(agare, "Ägarens verifikation").status_code == 303
    for c in (bokf, las):
        assert "Ägarens verifikation" in c.get("/verifikationer").text


def test_bokforare_kan_bokfora_men_inte_hantera_medlemmar(foretag):
    agare, bokf, _ = foretag
    assert _boka(bokf, "Bokförarens").status_code == 303
    r = bokf.post("/org/medlemmar/bjud-in", data={"csrf_token": sida_csrf(bokf, "/org/medlemmar"),
                                                  "email": "x@example.se", "roll": "agare"})
    assert r.status_code == 403
    r = bokf.post("/organisations", data={"csrf_token": sida_csrf(bokf), "name": "Kapat AB",
                                          "orgnr": "", "moms_period": "kvartal"})
    assert r.status_code == 403
    assert "Kapat AB" not in agare.get("/dashboard").text


def test_lasbehorig_kan_lasa_men_inte_andra_nagot(foretag):
    agare, _, las = foretag
    _boka(agare, "Syns för revisorn")
    assert "Syns för revisorn" in las.get("/verifikationer").text
    assert las.get("/rapporter").status_code == 200
    assert las.get("/org/logg").status_code == 200
    assert las.get("/org/export/sie4").status_code == 200
    r = _boka(las, "Revisorn försöker")
    assert r.status_code == 403
    assert "Revisorn försöker" not in agare.get("/verifikationer").text
    for url, data in [("/kontoplan", {"nummer": "4999", "namn": "x"}),
                      ("/bokslut/2026/las", {}), ("/moms/betalning", {})]:
        data["csrf_token"] = sida_csrf(las)
        assert las.post(url, data=data).status_code == 403, url


def test_lasbehorig_kan_andra_sitt_eget_losenord(foretag):
    _, _, las = foretag
    r = las.post("/konto/losenord", data={"csrf_token": sida_csrf(las), "nuvarande": "medlem-losen-1",
                                          "nytt": "revisorns-nya-1", "nytt_igen": "revisorns-nya-1"},
                 follow_redirects=False)
    assert r.status_code == 303


def test_bara_agare_kan_oppna_last_ar(foretag):
    agare, bokf, _ = foretag
    db_app = agare.app
    # låsning är tillåten för bokföraren
    bokf.post("/bokslut/2025/resultat", data={"csrf_token": sida_csrf(bokf), "kapital_konto": "2099"})
    bokf.post("/bokslut/2025/las", data={"csrf_token": sida_csrf(bokf)})
    r = bokf.post("/bokslut/2025/oppna", data={"csrf_token": sida_csrf(bokf)})
    assert r.status_code == 403


def test_inbjudan_galler_bara_inbjuden_adress(app):
    agare = klient(app)
    registrera(agare)
    _verifiera(agare, "agare@example.se")
    lank = _bjud_in(agare, "ratt@example.se", "bokforare")
    annan = klient(app)
    registrera(annan, "annan@example.se", "Annat AB")
    sida = annan.get(lank)
    assert "inbjudan gäller" in sida.text.lower()
    # sidan visar ingen knapp, men en angripare kan POST:a ändå
    r = annan.post(lank, data={"csrf_token": annan.cookies.get("bokfor_pre_csrf")})
    assert r.status_code == 400
    assert "Ägarbolaget" not in annan.get("/dashboard").text


def test_inbjudan_kraver_verifierad_agare(app):
    agare = klient(app)
    registrera(agare)
    r = agare.post("/org/medlemmar/bjud-in", data={"csrf_token": sida_csrf(agare, "/org/medlemmar"),
                                                   "email": "x@example.se", "roll": "las"})
    assert r.status_code == 400 and "Bekräfta" in r.text


def test_inbjudan_ar_engangs_och_kan_aterkallas(app):
    agare = klient(app)
    registrera(agare)
    _verifiera(agare, "agare@example.se")
    lank = _bjud_in(agare, "a1@example.se", "las")
    _gå_med_som_ny(klient(app), lank)
    assert klient(app).get(lank).status_code == 400
    lank2 = _bjud_in(agare, "a2@example.se", "las")
    db = db_av(app)
    inb = db.query(models.Inbjudan).filter_by(email="a2@example.se").one()
    agare.post(f"/org/inbjudningar/{inb.id}/aterkalla", data={"csrf_token": sida_csrf(agare, "/org/medlemmar")})
    assert klient(app).get(lank2).status_code == 400


def test_borttagen_medlem_forlorar_atkomst_direkt(foretag):
    agare, bokf, _ = foretag
    assert bokf.get("/verifikationer").status_code == 200
    db = db_av(agare.app)
    uid = db.query(models.User).filter_by(email="bokf@example.se").one().id
    r = agare.post(f"/org/medlemmar/{uid}/ta-bort", data={"csrf_token": sida_csrf(agare, "/org/medlemmar")},
                   follow_redirects=False)
    assert r.status_code == 303
    # sessionen lever, men har inget företag kvar
    r = bokf.get("/verifikationer")
    assert r.status_code == 403 and "inte åtkomst" in r.text
    r = bokf.post("/verifikationer/ny", data={"csrf_token": "x", "datum": "2026-03-01", "text": "Borttagen-bokar",
                                              "rad_0_konto": "5410", "rad_0_debet": "1",
                                              "rad_1_konto": "1930", "rad_1_kredit": "1"})
    assert r.status_code == 403
    assert "Borttagen-bokar" not in agare.get("/verifikationer").text


def test_sista_agaren_kan_inte_tas_bort_eller_degraderas(foretag):
    agare, _, _ = foretag
    db = db_av(agare.app)
    uid = db.query(models.User).filter_by(email="agare@example.se").one().id
    org_id = db.query(models.Medlemskap).filter_by(user_id=uid).one().organization_id
    r = agare.post(f"/konto/lamna/{org_id}", data={"csrf_token": sida_csrf(agare, "/org/medlemmar")})
    assert r.status_code == 400 and "ägare" in r.text
    with pytest.raises(Exception, match="minst en ägare"):
        konto.andra_roll(db, org_id, db.get(models.User, uid), uid, "las")


def test_rollbyte_slar_igenom_direkt(foretag):
    agare, bokf, _ = foretag
    db = db_av(agare.app)
    uid = db.query(models.User).filter_by(email="bokf@example.se").one().id
    agare.post(f"/org/medlemmar/{uid}/roll", data={"csrf_token": sida_csrf(agare, "/org/medlemmar"), "roll": "las"})
    assert _boka(bokf, "nu läsbehörig").status_code == 403


def test_ogiltig_roll_vagras(foretag):
    agare, _, _ = foretag
    db = db_av(agare.app)
    uid = db.query(models.User).filter_by(email="bokf@example.se").one().id
    r = agare.post(f"/org/medlemmar/{uid}/roll", data={"csrf_token": sida_csrf(agare, "/org/medlemmar"),
                                                       "roll": "superadmin"})
    assert r.status_code == 400


def test_medlem_i_tva_foretag_kan_byta_men_inte_till_andras(app):
    a = klient(app)
    registrera(a, "a@example.se", "A AB")
    _verifiera(a, "a@example.se")
    b = klient(app)
    registrera(b, "b@example.se", "B AB")
    _verifiera(b, "b@example.se")
    # A bjuder in B som bokförare
    r = a.post("/org/medlemmar/bjud-in", data={"csrf_token": sida_csrf(a, "/org/medlemmar"),
                                               "email": "b@example.se", "roll": "bokforare"})
    lank = senaste_lank("b@example.se", "/inbjudan/")
    sida = b.get(lank)
    assert b.post(lank, data={"csrf_token": _tok(sida.text)}, follow_redirects=False).status_code == 303
    assert "A AB" in b.get("/dashboard").text
    db = db_av(app)
    org_b = db.query(models.Organization).filter_by(name="B AB").one().id
    org_a = db.query(models.Organization).filter_by(name="A AB").one().id
    b.post(f"/org/byt/{org_b}", data={"csrf_token": sida_csrf(b)})
    assert "B AB" in b.get("/organisations").text
    # A är inte medlem i B: bytet vägras och avslöjar inget
    r = a.post(f"/org/byt/{org_b}", data={"csrf_token": sida_csrf(a)})
    assert r.status_code == 404
    assert "B AB" not in a.get("/dashboard").text


def test_befintliga_anvandare_blir_agare_vid_migrering(tmp_path):
    """En äldre databas utan medlemskap: alla användare ska bli ägare i sitt företag."""
    from sqlalchemy import text

    from app.db import init_db, make_engine
    e = make_engine(f"sqlite:///{tmp_path / 'gammal.db'}")
    init_db(e)
    with e.begin() as conn:
        conn.execute(text("INSERT INTO organizations (id, name, moms_period) VALUES (1, 'Gamla AB', 'kvartal')"))
        conn.execute(text("INSERT INTO users (id, email, password_hash, organization_id) "
                          "VALUES (1, 'gammal@example.se', 'x', 1)"))
        conn.execute(text("DELETE FROM medlemskap"))
    init_db(e)
    with e.connect() as conn:
        assert conn.execute(text("SELECT roll FROM medlemskap WHERE user_id = 1")).scalar() == "agare"


# ================================================================ ändringslogg
def test_bokforing_och_sakerhet_hamnar_i_loggen(foretag):
    agare, bokf, las = foretag
    _boka(bokf, "Kaffe till kontoret")
    sida = las.get("/org/logg").text
    for text in ("Verifikation bokförd", "Kaffe till kontoret", "bokf@example.se",
                 "Medlem inbjuden", "Medlem ansluten", "Konto skapat"):
        assert text in sida, text


def test_verifikationen_vet_vem_som_bokforde(foretag):
    _, bokf, _ = foretag
    _boka(bokf, "Vem var det?")
    db = db_av(bokf.app)
    v = db.query(models.Verifikation).filter_by(text="Vem var det?").one()
    assert v.skapad_av_id == db.query(models.User).filter_by(email="bokf@example.se").one().id


def test_misslyckad_inloggning_loggas(app):
    c = klient(app)
    registrera(c)
    logga_in(c, "agare@example.se", "fel-losenord")
    logga_in(c, "agare@example.se", "hemligt-losen-1")
    assert "Misslyckad inloggning" in c.get("/org/logg?kategori=sakerhet").text


def test_loggen_ar_obruten_och_upptacker_andringar(foretag):
    agare, bokf, _ = foretag
    for i in range(5):
        _boka(bokf, f"rad {i}")
    db = db_av(agare.app)
    org_id = db.query(models.Organization).first().id
    assert logg.verifiera_kedja(db, org_id)["ok"]
    assert "obruten" in agare.get("/org/logg?kontrollera=1").text
    # någon ändrar i efterhand direkt i databasen
    rad = db.query(models.Handelse).filter(models.Handelse.text.like("%rad 2%")).one()
    rad.text = rad.text.replace("rad 2", "rad två")
    db.commit()
    resultat = logg.verifiera_kedja(db, org_id)
    assert not resultat["ok"] and resultat["fel_vid"] == rad.id
    assert "bruten" in agare.get("/org/logg?kontrollera=1").text


def test_raderad_loggrad_upptacks(foretag):
    agare, bokf, _ = foretag
    for i in range(3):
        _boka(bokf, f"x{i}")
    db = db_av(agare.app)
    org_id = db.query(models.Organization).first().id
    offer = db.query(models.Handelse).filter(models.Handelse.text.like("%x1%")).one()
    db.delete(offer)
    db.commit()
    assert not logg.verifiera_kedja(db, org_id)["ok"]


def test_loggen_syns_bara_for_egna_foretaget(app):
    a, b = klient(app), klient(app)
    registrera(a, "a@example.se", "A AB")
    _boka(a, "A:s hemlighet")
    registrera(b, "b@example.se", "B AB")
    assert "A:s hemlighet" not in b.get("/org/logg").text
    assert "A:s hemlighet" not in b.get("/org/logg.csv").text


def test_logg_csv_neutraliserar_formler(app):
    c = klient(app)
    registrera(c)
    _boka(c, "=HYPERLINK(\"http://evil\")")
    csv_text = c.get("/org/logg.csv").content.decode("utf-8-sig")
    assert '\n"=HYPERLINK' not in csv_text and ";=HYPERLINK" not in csv_text


def test_ingen_rutt_i_appen_andrar_eller_raderar_loggen():
    """Loggen är append-only: ingen kod utanför logg.py skriver till handelser."""
    import pathlib
    for f in pathlib.Path("app").glob("*.py"):
        if f.name == "logg.py":
            continue
        kod = f.read_text(encoding="utf-8")
        assert "Handelse).filter" not in kod or "delete" not in kod, f
        assert not re.search(r"Handelse\b.*\.(delete|update)\(", kod), f
