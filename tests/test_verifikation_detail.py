"""Verifikationsdetalj: rendera, org-isering, annulleringskedjor."""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/t.db")
    with TestClient(app) as c:
        yield c


def _register(c, email="detail@x.se"):
    tok = c.get("/register").cookies.get("bokfor_pre_csrf")
    r = c.post("/register", data={"accept_terms": "1", "email": email, "password": "lösenord123",
                                  "org_name": "Detail AB", "orgnr": "", "csrf_token": tok},
               follow_redirects=False)
    assert r.status_code == 303


def test_detail_visar_rader_och_summor(client):
    _register(client)
    import re
    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"',
                    client.get("/verifikationer/ny").text).group(1)
    r = client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-18", "text": "internet Telia",
        "rad_0_konto": "6212", "rad_0_debet": "300", "rad_0_moms": "25",
        "rad_1_konto": "1930", "rad_1_debet": "", "rad_1_kredit": "300",
    }, follow_redirects=False)
    assert r.status_code == 303
    # hitta verifikation-id ur redirect
    loc = r.headers["location"]
    vid = loc.rsplit("v", 1)[-1]
    r = client.get(f"/verifikationer/{vid}")
    assert r.status_code == 200
    assert "6212" in r.text and "300,00" in r.text and "25%" in r.text
    assert "Summa" in r.text


def test_annullerad_detalj_lankar_till_motverifikat(client):
    import re
    _register(client)
    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"',
                    client.get("/verifikationer/ny").text).group(1)
    client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-18", "text": "fel bokning",
        "rad_0_konto": "6212", "rad_0_debet": "100",
        "rad_1_konto": "1930", "rad_1_kredit": "100",
    }, follow_redirects=False)
    r = client.get("/verifikationer")
    assert r.status_code == 200
    vid = r.text.split('id="v"', 1)[0]
    import re
    m = re.search(r'href="/verifikationer/(\d+)"', r.text)
    assert m, "lista ska länka till detalj"
    vid = m.group(1)
    # annullera via formulär
    dtok = re.search(r'name="csrf_token" value="([0-9a-f]+)"', client.get(f"/verifikationer/{vid}").text).group(1)
    r = client.post(f"/verifikationer/{vid}/annullera",
                    data={"csrf_token": dtok}, follow_redirects=False)
    assert r.status_code == 303
    r = client.get(f"/verifikationer/{vid}")
    assert "Annullerad av" in r.text and "motverifikation" in r.text


def test_annan_organisations_verifikation_404(client):
    import re
    _register(client, "org1@x.se")
    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"',
                    client.get("/verifikationer/ny").text).group(1)
    client.post("/verifikationer/ny", data={
        "csrf_token": tok, "datum": "2026-09-18", "text": "org1",
        "rad_0_konto": "1930", "rad_0_debet": "100",
        "rad_1_konto": "3001", "rad_1_kredit": "100",
    }, follow_redirects=False)
    import re
    r = client.get("/verifikationer")
    vid = re.search(r'href="/verifikationer/(\d+)"', r.text).group(1)
    # byt organisation: registrera org2
    c2 = TestClient(client.app)
    _register(c2, "org2@x.se")
    r = c2.get(f"/verifikationer/{vid}")
    assert r.status_code == 404
