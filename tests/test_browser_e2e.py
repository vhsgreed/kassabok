"""Webbläsartest av verifikationsformuläret (riktig Chromium, riktig JS).

Pytest-sviten i övrigt POSTar direkt till servern och såg därför aldrig att
det guidade läget i det gamla formuläret inte gick att spara. Det här testet
kör sidan som en användare gör.

Kräver: pip install playwright && playwright install chromium
Hoppas över automatiskt om Playwright/Chromium saknas.
"""
import os
import socket
import threading
import time

import pytest

pw = pytest.importorskip("playwright.sync_api")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import uvicorn

    from app.main import create_app
    db = tmp_path_factory.mktemp("e2e") / "e2e.db"
    app = create_app(f"sqlite:///{db}")
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=5)


@pytest.fixture(scope="module")
def page(server):
    with pw.sync_playwright() as p:
        try:
            kw = {}
            if os.path.exists("/opt/pw-browsers/chromium"):
                kw["executable_path"] = "/opt/pw-browsers/chromium"
            browser = p.chromium.launch(**kw)
        except Exception as e:  # Chromium ej installerad
            pytest.skip(f"Chromium saknas: {e}")
        pg = browser.new_page()
        pg.goto(server + "/register")
        pg.fill("[name=org_name]", "E2E AB")
        pg.fill("[name=email]", "e2e@example.se")
        pg.fill("[name=password]", "hemligt123")
        pg.check("[name=accept_terms]")
        pg.click("button[type=submit]")
        pg.wait_for_url("**/dashboard")
        yield pg
        browser.close()


def test_bokfor_inkl_moms_med_tangentbord(page, server):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server + "/verifikationer/ny")
    page.fill("#beskrivning", "Telia internet")
    page.fill("[name=datum]", "2026-08-01")
    rader = page.locator("#rader tr.rad")
    rader.nth(0).locator("input.konto").fill("6230")
    rader.nth(0).locator("input.debet").fill("1250")
    rader.nth(0).locator("select.moms").select_option("25")
    rader.nth(0).locator("input.brutto").check()
    assert "2641" in rader.nth(0).locator(".rad-hint").inner_text()
    rader.nth(1).locator("input.konto").fill("1930")
    rader.nth(1).locator("input.kredit").click()
    page.keyboard.type("=")  # fyller differensen
    assert rader.nth(1).locator("input.kredit").input_value() == "1250,00"
    assert page.inner_text("#balans_status") == "Balanserar"
    page.keyboard.press("Control+Enter")
    page.wait_for_url("**/verifikationer/ny?sparad=*")
    assert "bokförd" in page.inner_text(".toast")
    assert not errors


def test_snabbmall_fyller_balanserade_rader(page, server):
    page.goto(server + "/verifikationer/ny")
    page.fill("#beskrivning", "Faktura 1001")
    page.click("details.mall > summary")
    page.select_option("#m_typ", "intakt")
    page.fill("#m_belopp", "10000")
    page.select_option("#m_inkl", "exkl")
    page.fill("#m_konto", "3001")
    page.select_option("#m_mot", "1510")
    page.click("#m_fyll")
    assert page.inner_text("#balans_status") == "Balanserar"
    page.click("#spara")
    page.wait_for_url("**/verifikationer/ny?sparad=*")
    page.goto(server + "/rapporter?vy=moms")
    assert "2 500,00" in page.inner_text("main")


def test_obalans_kan_inte_sparas(page, server):
    page.goto(server + "/verifikationer/ny")
    page.fill("#beskrivning", "Obalans")
    rader = page.locator("#rader tr.rad")
    rader.nth(0).locator("input.konto").fill("6212")
    rader.nth(0).locator("input.debet").fill("100")
    rader.nth(1).locator("input.konto").fill("1930")
    rader.nth(1).locator("input.kredit").fill("90")
    assert page.is_disabled("#spara")
    assert "Differens" in page.inner_text("#balans_status")


# ---------- verifikationsunderlag i riktig webbläsare ----------
def _png(bredd=160, hojd=120, farg=(214, 86, 60)) -> bytes:
    """Minimal men giltig PNG, så att <img> faktiskt kan rendera den."""
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes(farg) * bredd for _ in range(hojd))

    def chunk(typ, data):
        c = typ + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", bredd, hojd, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def test_underlag_laddas_upp_visas_och_farlig_fil_vagras(page, server, tmp_path):
    fel = []
    dialoger = []
    page.on("pageerror", lambda e: fel.append(str(e)))
    page.on("dialog", lambda d: (dialoger.append(d.message), d.dismiss()))

    # bokför en verifikation att hänga underlaget på
    page.goto(server + "/verifikationer/ny")
    page.fill("#beskrivning", "Kontorsstol med kvitto")
    page.fill("[name=datum]", "2026-08-02")
    rader = page.locator("#rader tr.rad")
    rader.nth(0).locator("input.konto").fill("5410")
    rader.nth(0).locator("input.debet").fill("1250")
    rader.nth(1).locator("input.konto").fill("1930")
    rader.nth(1).locator("input.kredit").fill("1250")
    page.click("#spara")
    page.wait_for_url("**/verifikationer/ny?sparad=*")

    page.goto(server + "/verifikationer")
    page.locator("table a").first.click()
    page.wait_for_selector(".underlagslista, .underlag-form")

    kvitto = tmp_path / "kvitto.png"
    kvitto.write_bytes(_png())
    page.set_input_files("[name=underlag_fil]", str(kvitto))
    page.click("button:has-text('Ladda upp')")
    page.wait_for_selector(".underlagslista li")
    assert "kvitto.png" in page.inner_text(".underlagslista")
    # bilden hämtas från /underlag/<id> och renderas (naturalWidth > 0)
    assert page.locator(".underlag-tumnagel img").first.evaluate("e => e.naturalWidth") == 160

    # SVG med skript ska vägras: fel visas och inget nytt underlag dyker upp
    ond = tmp_path / "ond.svg"
    ond.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    page.set_input_files("[name=underlag_fil]", str(ond))
    page.click("button:has-text('Ladda upp')")
    page.wait_for_selector(".error")
    assert "stöds inte" in page.inner_text(".error")
    assert page.locator(".underlagslista li").count() == 1
    assert not dialoger, "en uppladdad fil lyckades köra skript"
    assert not fel

