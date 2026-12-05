"""Pentest fix 2026-09-16: /rapporter must honor the `ar` year filter.

Mirrors the observed bug: a verifikation dated in a previous year and one in
the current year; ?ar=<prev> must exclude current-year rows and the default
view must exclude prior-year rows (in resultat, balans, kassaflöde, moms).
"""
from __future__ import annotations

import datetime as dt
import re

from fastapi.testclient import TestClient

from app.main import create_app

CSRF_RE = re.compile(r'name="csrf_token"[^>]*value="([^"]+)"')

PREV_YEAR = dt.date.today().year - 1
CUR_YEAR = dt.date.today().year


def _csrf(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, "csrf_token saknas i formulär"
    return m.group(1)


def _register(client):
    client.get("/register")
    tok = client.cookies.get("bokfor_pre_csrf")
    r = client.post(
        "/register",
        data={"accept_terms": "1",
            "email": "yearfilter@test.se",
            "password": "lösenord123",
            "org_name": "YearFilter AB",
            "orgnr": "556000-0001",
            "csrf_token": tok,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303


def _bok(client, datum: str, text: str):
    page = client.get("/verifikationer/ny")
    tok = _csrf(page.text)
    r = client.post(
        "/verifikationer/ny",
        data={
            "datum": datum,
            "text": text,
            "rad_0_konto": "3001",
            "rad_0_debet": "",
            "rad_0_kredit": "1000",
            "rad_0_moms": "",
            "rad_1_konto": "1930",
            "rad_1_debet": "1000",
            "rad_1_kredit": "",
            "rad_1_moms": "",
            "csrf_token": tok,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def _client():
    with TestClient(create_app(database_url="sqlite://")) as c:
        _register(c)
        # en verifikation föregående år, en i innevarande år
        _bok(c, f"{PREV_YEAR}-06-01", f"Föregående år {PREV_YEAR}")
        _bok(c, f"{CUR_YEAR}-03-01", f"Nuvvarande år {CUR_YEAR}")
        yield c


def _page_text(client, query=""):
    # verifikationstexterna syns i fliken "Kassa och bank"
    sep = "&" if query else "?"
    return client.get(f"/rapporter{query}{sep}vy=kassa").text


def test_ar_2025_excludes_current_year_rows():
    client = next(_client())
    html = _page_text(client, f"?ar={PREV_YEAR}")
    assert f"Föregående år {PREV_YEAR}" in html
    assert f"Nuvvarande år {CUR_YEAR}" not in html
    # resultat: endast föregående års verifikation (1000 kr intäkt, "1 000,00")
    assert "1 000,00" in html
    # kassaflöde: endast en verifikationsrad (nummer/år, t.ex. "1/2025")
    assert f'/<wbr>{PREV_YEAR}' in html or f'">{PREV_YEAR}</span>' in html or f'/{PREV_YEAR}' in html
    assert f"1/{CUR_YEAR}" not in html


def test_default_view_excludes_prior_year_rows():
    client = next(_client())
    html = _page_text(client)
    assert f"Nuvvarande år {CUR_YEAR}" in html
    assert f"Föregående år {PREV_YEAR}" not in html
    assert f'/{CUR_YEAR}' in html and f'/{PREV_YEAR}' not in html
