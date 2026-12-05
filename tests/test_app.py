import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/test.db")
    with TestClient(app) as c:
        yield c


def _register(client, email="test@example.com", org="Testföretag AB", orgnr="556677-8899"):
    r = client.get("/register")
    tok = r.cookies.get("bokfor_pre_csrf")
    r = client.post(
        "/register",
        data={"accept_terms": "1", "email": email, "password": "hemligthet12", "org_name": org, "orgnr": orgnr, "csrf_token": tok},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r


def test_full_auth_flow(client):
    _register(client)
    assert "Testföretag AB" in client.get("/dashboard").text

    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"', client.get("/verifikationer/ny").text).group(1)
    r = client.post("/logout", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303

    logtok = re.search(r'name="csrf_token" value="([0-9a-f]+)"', client.get("/login").text).group(1)
    r = client.post("/login", data={"email": "test@example.com", "password": "hemligthet12",
                                    "csrf_token": logtok}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/dashboard").status_code == 200


def test_login_wrong_password_rejected(client):
    _register(client, email="unbal@example.com")
    client.cookies.clear()          # /login omdirigerar till /dashboard när man är inloggad
    logtok = re.search(r'name="csrf_token" value="([0-9a-f]+)"', client.get("/login").text).group(1)
    r = client.post("/login", data={"email": "unbal@example.com", "password": "fel",
                                    "csrf_token": logtok}, follow_redirects=False)
    assert r.status_code == 401


def test_verifikation_form_rejects_unknown_konto(client):
    _register(client, email="unbal@example.com")
    r = client.get("/verifikationer/ny")
    assert r.status_code == 200
    tok = re.search(r'name="csrf_token" value="([0-9a-f]+)"', r.text).group(1)
    r = client.post(
        "/verifikationer/ny",
        data={
            "csrf_token": tok, "datum": "2026-09-15", "text": "Okänt konto",
            "rad_0_konto": "9999", "rad_0_debet": "100", "rad_0_kredit": "", "rad_0_moms": "",
            "rad_1_konto": "3001", "rad_1_debet": "", "rad_1_kredit": "100", "rad_1_moms": "",
        },
    )
    assert r.status_code == 400
    assert 'class="error"' in r.text
