"""Edge-case-svit, HTTP-kanten + negativa rapporter (del 2 av edge-case-sviten)."""
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import models
from app.db import make_engine, make_session_factory
from app.main import create_app
from app.services import konto_saldon, sparra_ar

SEED = Path(__file__).resolve().parents[1] / "seed" / "kontoplan.json"


def _mkclient(tmp_path):
    url = f"sqlite:///{tmp_path}/edge.db"
    app = create_app(url)
    with TestClient(app) as c:
        s = make_session_factory(make_engine(url))()
        for row in json.loads(SEED.read_text(encoding="utf-8")):
            n = row["nummer"]
            s.merge(models.Konto(nummer=n, namn=row["namn"], klass=n // 1000,
                                  grupp=n // 100, moms_sats=row.get("moms_sats")))
        s.commit()
        s.close()
        yield c


def _csrf(c, path):
    r = c.get(path)
    m = re.search(r'name="csrf_token" value="([0-9a-f]+)"', r.text)
    return m.group(1) if m else None


def _register(c, email):
    tok = _csrf(c, "/register")
    orgnr = str(abs(hash(email)) % 10**10).zfill(10)  # unikt per org (orgnr har UNIQUE)
    r = c.post("/register", data={"accept_terms": "1", "email": email, "password": "lösenord123",
                                  "org_name": email, "orgnr": orgnr,
                                  "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    return r


def _boka_via_ui(c, datum, rader, text="Edge", csrf=None):
    data = {"datum": datum, "text": text,
            "csrf_token": csrf or _csrf(c, "/verifikationer/ny")}
    for i, (konto, debet, kredit) in enumerate(rader):
        data[f"rad_{i}_konto"] = konto
        data[f"rad_{i}_debet"] = debet
        data[f"rad_{i}_kredit"] = kredit
    return c.post("/verifikationer/ny", data=data, follow_redirects=False)


def _db(tmp_path):
    return make_session_factory(make_engine(f"sqlite:///{tmp_path}/edge.db"))()


def test_http_bruddatum_faller_tillbaka_pa_idag_dokumenterat(tmp_path):
    """Dokumenterat beteende (designbeslut, ej fixat): ogiltigt datumformat
    faller tyst tillbaka på dagens datum — verifikationen bokas ändå."""
    c = next(_mkclient(tmp_path))
    _register(c, "edge1@x.se")
    r = _boka_via_ui(c, "inte-ett-datum",
                     [("1930", "1.00", ""), ("3001", "", "1.00")])
    assert r.status_code == 303  # bokad, med dagens datum


def test_http_rad_med_konto_men_tomt_belopp_avvisas(tmp_path):
    c = next(_mkclient(tmp_path))
    _register(c, "edge2@x.se")
    r = _boka_via_ui(c, "2026-03-01", [("4000", "", ""), ("1930", "", "1.00")])
    assert r.status_code == 400


def test_http_radgap_rad0_saknas_rad1_finns(tmp_path):
    """rad_0 saknas helt men rad_1 finns: raderna ska ändå läsas. I UI:t kan
    användaren ta bort rad 0 -> luckor i indexeringen är normala (ändrat
    2026-09-18; tidigare avvisades verifikationen med 'saknar rader')."""
    c = next(_mkclient(tmp_path))
    _register(c, "edge3@x.se")
    tok = _csrf(c, "/verifikationer/ny")
    data = {"datum": "2026-03-01", "text": "Gap", "csrf_token": tok,
            "rad_1_konto": "1930", "rad_1_debet": "1.00", "rad_1_kredit": "",
            "rad_2_konto": "3001", "rad_2_debet": "", "rad_2_kredit": "1.00"}
    r = c.post("/verifikationer/ny", data=data, follow_redirects=False)
    assert r.status_code == 303


def test_http_200_rader_via_formular(tmp_path):
    c = next(_mkclient(tmp_path))
    _register(c, "edge4@x.se")
    rader = [("4000", "1.01", "")] * 199 + [("1930", "", "200.99")]
    r = _boka_via_ui(c, "2026-03-01", rader, text="Massa")
    assert r.status_code == 303


def test_http_session_med_fel_signatur_hammar_pa_login(tmp_path):
    c = next(_mkclient(tmp_path))
    _register(c, "edge5@x.se")
    c.cookies.set("bokfor_session", "trasigt-inte-signerat-xyz")
    r = c.get("/verifikationer", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_http_org_isolering_session_fran_org_a_kan_inte_annulera_org_b(tmp_path):
    """VIKTIGT: org A:s session får inte se/böka org B:s verifikationer."""
    c = next(_mkclient(tmp_path))
    _register(c, "orga@x.se")  # org A
    _boka_via_ui(c, "2026-03-01",
                 [("1930", "5.00", ""), ("3001", "", "5.00")], text="Org A ver")

    # org B registreras i samma app (egen org, egen session)
    _register(c, "orgb@x.se")
    r = _boka_via_ui(c, "2026-03-01",
                     [("1930", "7.00", ""), ("3001", "", "7.00")], text="Org B ver")
    assert r.status_code == 303

    # org B:s lista ska inte innehålla org A:s verifikationer
    lista = c.get("/verifikationer").text
    assert "Org A ver" not in lista
    assert "Org B ver" in lista

    # org B försöker annullera org A:s verifikation: ska vara no-op
    s = _db(tmp_path)
    ver_a = s.query(models.Verifikation).filter_by(text="Org A ver").first()
    tok = _csrf(c, "/verifikationer/ny")
    c.post(f"/verifikationer/{ver_a.id}/annullera", data={"csrf_token": tok},
           follow_redirects=False)
    s.refresh(ver_a)
    assert ver_a.annulled_by_id is None  # org A:s verifikation orörd
    s.close()


def test_http_annulera_tva_ganger_idempotent(tmp_path):
    c = next(_mkclient(tmp_path))
    _register(c, "edge6@x.se")
    _boka_via_ui(c, "2026-03-01", [("1930", "5.00", ""), ("3001", "", "5.00")])
    tok = _csrf(c, "/verifikationer/ny")
    s = _db(tmp_path)
    vid = s.query(models.Verifikation).filter_by(text="Edge").first().id
    s.close()
    r1 = c.post(f"/verifikationer/{vid}/annullera", data={"csrf_token": tok},
                follow_redirects=False)
    r2 = c.post(f"/verifikationer/{vid}/annullera", data={"csrf_token": tok},
                follow_redirects=False)
    assert r1.status_code == r2.status_code == 303
    s = _db(tmp_path)
    mot = [v for v in s.query(models.Verifikation).all() if v.annulled_by_id == vid]
    assert len(mot) == 1  # bara EN motverifikation trots dubbelklick
    s.close()


def test_http_sparra_ar_och_forsok_boka_via_ui(tmp_path):
    c = next(_mkclient(tmp_path))
    _register(c, "edge7@x.se")
    s = _db(tmp_path)
    org = s.query(models.Organization).first()
    sparra_ar(s, org.id, 2025)
    s.close()
    r = _boka_via_ui(c, "2025-06-01",
                     [("1930", "1.00", ""), ("3001", "", "1.00")])
    assert r.status_code == 400


def test_http_brutto_toggle_fungerar_via_ui(tmp_path):
    """Regression för fixad bugg: expand_moms-resultatet användes aldrig i
    POST-hanteraren — brutto-rader togs tyst bort vid bokning via UI."""
    c = next(_mkclient(tmp_path))
    _register(c, "edge8@x.se")
    tok = _csrf(c, "/verifikationer/ny")
    data = {"datum": "2026-03-01", "text": "Brutto", "csrf_token": tok,
            "rad_0_konto": "3001", "rad_0_debet": "", "rad_0_kredit": "255",
            "rad_0_moms": "25", "rad_0_brutto": "on",
            "rad_1_konto": "1930", "rad_1_debet": "255", "rad_1_kredit": ""}
    r = c.post("/verifikationer/ny", data=data, follow_redirects=False)
    assert r.status_code == 303
    s = _db(tmp_path)
    org = s.query(models.Organization).first()
    saldon = konto_saldon(s, org.id, 2026)
    s.close()
    assert saldon[3001] == -20400 and saldon[2611] == -5100 and saldon[1930] == 25500
    # 2611 kreditsaldo (utgående moms-skuld, BAS), 3001 kreditsaldo (intäkt netto)
