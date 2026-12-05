"""Rutter för konto och säkerhet, medlemmar och ändringslogg.

Installeras av create_app() via installera(app, h), där h bär de hjälpare som
redan finns i main.py (inloggningskrav, rendering, sessioner). Logiken ligger i
app/konto.py; här finns bara HTTP-lagret.

Varje POST kontrollerar CSRF. Sidor med engångslänkar (verifiera, återställ,
inbjudan) laddar inte analysskriptet och skickar ingen Referer, så att token i
adressen inte läcker till tredje part.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import time
from urllib.parse import urlencode

from fastapi import Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import konto, logg, models, tvafaktor
from .security import csrf_ok, new_csrf_token
from .services import ValidationError

MEDDELANDEN = {
    "losenord_bytt": ("ok", "Lösenordet är bytt. Alla andra inloggningar har loggats ut."),
    "sessioner_avslutade": ("ok", "Alla andra inloggningar är utloggade."),
    "session_avslutad": ("ok", "Inloggningen är avslutad."),
    "verifiering_skickad": ("ok", "Vi har skickat en ny länk. Kolla inkorgen (och skräpposten)."),
    "verifiering_tak": ("error", "Du har begärt flera länkar nyss. Vänta en stund och försök igen."),
    "tvafaktor_av": ("ok", "Tvåfaktorsinloggning är avstängd."),
    "medlem_inbjuden": ("ok", "Inbjudan är skickad."),
    "roll_andrad": ("ok", "Rollen är ändrad."),
    "medlem_borttagen": ("ok", "Medlemmen är borttagen."),
    "inbjudan_aterkallad": ("ok", "Inbjudan är återkallad."),
    "lamnat": ("ok", "Du har lämnat företaget."),
    "valkommen": ("ok", "Välkommen! Du är nu medlem."),
    "foretag_bytt": ("ok", "Du arbetar nu i det valda företaget."),
    "tvafaktor_sparrad": ("error", "För många felaktiga koder. Logga in igen."),
}

MAX_GLOMT_PER_IP = 10


def _handtag(sid: str) -> str:
    """Offentligt id för en session. Sid:en själv är en hemlighet och visas aldrig."""
    return hashlib.sha256(sid.encode()).hexdigest()[:16]


def installera(app, h) -> None:
    get_db, require_login, render, ctx = h.get_db, h.require_login, h.render, h.ctx
    session_of, settings = h.session_of, h.settings

    h.meddelanden.update(MEDDELANDEN)       # samma ?msg=-mekanism som resten av appen

    def _flash(request: Request):
        return h.meddelanden.get(request.query_params.get("msg", ""))

    def _sida(request, data, mall, status=200, **kw):
        c = ctx(request, data, **kw)
        c["flash"] = c.get("flash") or _flash(request)
        return render(request, mall, c, status)

    def _publik(request: Request, mall: str, status: int = 200, **kw):
        """Publik sida med double-submit-CSRF, utan analysskript och utan Referer."""
        tok = new_csrf_token()
        c = {"session_data": {}, "csrf_token": tok, "flash": _flash(request), "nav": "",
             "inga_analys": True, "roll": None, "roller": models.ROLLER,
             "foretag_lista": [], "email_ej_verifierad": False, "user": None}
        c.update(kw)
        resp = render(request, mall, c, status)
        resp.set_cookie("bokfor_pre_csrf", tok, samesite="lax", httponly=True,
                        secure=settings.env == "prod")
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    def _pre_csrf_ok(request: Request, token: str) -> bool:
        return csrf_ok({"csrf": request.cookies.get("bokfor_pre_csrf", "")}, token)

    # ================= tvåfaktor vid inloggning =================
    def _vantande(request: Request, db: Session):
        data = session_of(request) or {}
        rad = h.sessionsrad(db, data)
        if rad is None or rad.mfa_ok != 0:
            return None, None, data
        return rad, db.get(models.User, rad.user_id), data

    @app.get("/login/2fa", response_class=HTMLResponse)
    def tvafaktor_form(request: Request, db: Session = Depends(get_db)):
        rad, user, data = _vantande(request, db)
        if rad is None:
            return RedirectResponse("/login", 303)
        return _sida(request, data, "login_2fa.html", user=None, error=None)

    @app.post("/login/2fa")
    async def tvafaktor_post(request: Request, db: Session = Depends(get_db),
                             kod: str = Form(""), csrf_token: str = Form("")):
        rad, user, data = _vantande(request, db)
        if rad is None or user is None:
            return RedirectResponse("/login", 303)
        if not csrf_ok(data, csrf_token):
            return _sida(request, data, "login_2fa.html", 400, user=None,
                         error="Formuläret hade gått ut. Försök igen.")
        ip = h.klient_ip(request)
        if konto.kontrollera_tvafaktor(db, user, kod):
            # Ny session efter höjd behörighet: den halvfärdiga sid:en kasseras.
            db.delete(rad)
            sid = h.ny_session(db, user, request, mfa_ok=True)
            user.senast_inloggad_at = konto.nu()
            logg.logga(db, "inloggning", user.organization_id, user_id=user.id, ip=ip, text="med tvåfaktor")
            db.commit()
            resp = RedirectResponse("/dashboard", 303)
            h.satt_sessionskaka(resp, user, sid)
            return resp
        rad.mfa_forsok = (rad.mfa_forsok or 0) + 1
        logg.logga(db, "tvafaktor_misslyckad", user.organization_id, user_id=user.id, ip=ip)
        if rad.mfa_forsok >= konto.MAX_TVAFAKTOR_FORSOK:
            db.delete(rad)
            logg.logga(db, "inloggning_sparrad", user.organization_id, user_id=user.id, ip=ip,
                       text="för många felaktiga tvåfaktorskoder")
            db.commit()
            resp = RedirectResponse("/login?msg=tvafaktor_sparrad", 303)
            resp.delete_cookie(settings.session_cookie)
            return resp
        db.commit()
        return _sida(request, data, "login_2fa.html", 401, user=None,
                     error="Koden stämmer inte. Försök igen.")

    @app.post("/login/2fa/avbryt")
    async def tvafaktor_avbryt(request: Request, db: Session = Depends(get_db), csrf_token: str = Form("")):
        rad, _, data = _vantande(request, db)
        if rad is not None and csrf_ok(data, csrf_token):
            db.delete(rad)
            db.commit()
        resp = RedirectResponse("/login", 303)
        resp.delete_cookie(settings.session_cookie)
        return resp

    # ================= konto och säkerhet =================
    def _sakerhet_ctx(request, db, user, data, **kw):
        sid = (data or {}).get("sid", "")
        sessioner = []
        # NULL (äldre sessioner) räknas som klar; "!= 0" i SQL släpper inte igenom NULL
        for s in db.scalars(select(models.LoginSession).where(
                models.LoginSession.user_id == user.id,
                or_(models.LoginSession.mfa_ok.is_(None), models.LoginSession.mfa_ok != 0))
                .order_by(models.LoginSession.created_at.desc())):
            sessioner.append({"handtag": _handtag(s.sid), "denna": s.sid == sid,
                              "skapad": s.created_at, "senast": s.senast_sedd or s.created_at,
                              "ip": s.ip or "okänd", "ua": _kort_ua(s.user_agent)})
        return dict(user=user, org=h.org_of(db, user), nav="konto", sessioner=sessioner,
                    kvar_koder=konto.kvarvarande_koder(db, user) if user.har_tvafaktor else 0,
                    error=None, **kw)

    @app.get("/konto")
    def konto_start():
        return RedirectResponse("/konto/sakerhet", 303)

    @app.get("/konto/sakerhet", response_class=HTMLResponse)
    def sakerhet(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        return _sida(request, data, "konto_sakerhet.html", **_sakerhet_ctx(request, db, user, data))

    @app.post("/konto/losenord")
    async def byt_losenord(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                           csrf_token: str = Form(""), nuvarande: str = Form(""),
                           nytt: str = Form(""), nytt_igen: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        try:
            if nytt != nytt_igen:
                raise ValidationError("De två nya lösenorden är inte lika")
            konto.byt_losenord(db, user, nuvarande, nytt, behall_sid=data.get("sid"))
        except ValidationError as e:
            db.rollback()
            return _sida(request, data, "konto_sakerhet.html", 400,
                         **{**_sakerhet_ctx(request, db, user, data), "error": str(e), "fel_del": "losenord"})
        return RedirectResponse("/konto/sakerhet?msg=losenord_bytt", 303)

    @app.post("/konto/sessioner/avsluta-ovriga")
    async def avsluta_ovriga(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                             csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        antal = konto.avsluta_sessioner(db, user, utom_sid=data.get("sid"))
        logg.logga(db, "sessioner_avslutade", user.organization_id, text=f"{antal} sessioner")
        db.commit()
        return RedirectResponse("/konto/sakerhet?msg=sessioner_avslutade", 303)

    @app.post("/konto/sessioner/{handtag}/avsluta")
    async def avsluta_session(handtag: str, request: Request, login=Depends(require_login),
                              db: Session = Depends(get_db), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        for s in db.scalars(select(models.LoginSession).where(models.LoginSession.user_id == user.id)):
            if _handtag(s.sid) == handtag[:16] and s.sid != data.get("sid"):
                db.delete(s)
                logg.logga(db, "sessioner_avslutade", user.organization_id, text="1 session")
                db.commit()
                break
        return RedirectResponse("/konto/sakerhet?msg=session_avslutad", 303)

    @app.post("/konto/verifiera/skicka-igen")
    async def skicka_igen(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                          csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        ok = konto.skicka_verifiering(db, user)
        return RedirectResponse("/konto/sakerhet?msg=" + ("verifiering_skickad" if ok else "verifiering_tak"), 303)

    # ---------- tvåfaktor: aktivera / avaktivera ----------
    @app.post("/konto/2fa/paborja")
    async def tvafaktor_paborja(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                                csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        if not user.har_tvafaktor:
            konto.paborja_tvafaktor(db, user)
        return RedirectResponse("/konto/2fa/aktivera", 303)

    def _aktivera_sida(request, data, user, db, status=200, error=None):
        hemlighet = konto.pagaende_hemlighet(user)
        if hemlighet is None:
            return RedirectResponse("/konto/sakerhet", 303)
        uri = tvafaktor.otpauth_uri(hemlighet, user.email)
        resp = _sida(request, data, "tvafaktor_aktivera.html", status, user=user, org=h.org_of(db, user),
                     nav="konto", qr=tvafaktor.qr_svg(uri), hemlighet=tvafaktor.formatera_hemlighet(hemlighet),
                     error=error)
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @app.get("/konto/2fa/aktivera", response_class=HTMLResponse)
    def tvafaktor_aktivera_form(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        return _aktivera_sida(request, data, user, db)

    @app.post("/konto/2fa/aktivera")
    async def tvafaktor_aktivera(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                                 csrf_token: str = Form(""), kod: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        try:
            koder = konto.aktivera_tvafaktor(db, user, kod)
        except ValidationError as e:
            db.rollback()
            return _aktivera_sida(request, data, user, db, 400, str(e))
        # Andra sessioner skapades utan tvåfaktor: logga ut dem.
        konto.avsluta_sessioner(db, user, utom_sid=data.get("sid"))
        db.commit()
        return _koder_sida(request, data, user, db, koder, ny=True)

    def _koder_sida(request, data, user, db, koder, ny=False):
        resp = _sida(request, data, "tvafaktor_koder.html", user=user, org=h.org_of(db, user),
                     nav="konto", koder=koder, ny=ny)
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @app.post("/konto/2fa/nya-koder")
    async def tvafaktor_nya_koder(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                                  csrf_token: str = Form(""), kod: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        try:
            koder = konto.regenerera_koder(db, user, kod)
        except ValidationError as e:
            db.rollback()
            return _sida(request, data, "konto_sakerhet.html", 400,
                         **{**_sakerhet_ctx(request, db, user, data), "error": str(e), "fel_del": "koder"})
        return _koder_sida(request, data, user, db, koder)

    @app.post("/konto/2fa/avaktivera")
    async def tvafaktor_avaktivera(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                                   csrf_token: str = Form(""), losenord: str = Form(""), kod: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/konto/sakerhet?msg=csrf", 303)
        try:
            konto.avaktivera_tvafaktor(db, user, losenord, kod)
        except ValidationError as e:
            db.rollback()
            return _sida(request, data, "konto_sakerhet.html", 400,
                         **{**_sakerhet_ctx(request, db, user, data), "error": str(e), "fel_del": "avaktivera"})
        return RedirectResponse("/konto/sakerhet?msg=tvafaktor_av", 303)

    @app.post("/konto/lamna/{org_id:int}")
    async def lamna_foretag(org_id: int, request: Request, login=Depends(require_login),
                            db: Session = Depends(get_db), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/org/medlemmar?msg=csrf", 303)
        try:
            konto.ta_bort_medlem(db, org_id, user, user.id)
        except ValidationError as e:
            db.rollback()
            return render(request, "error.html", ctx(request, data, user=user, org=h.org_of(db, user),
                                                     title="Kunde inte lämna företaget", text=str(e)), 400)
        return RedirectResponse("/dashboard?msg=lamnat", 303)

    # ================= publika flöden: verifiering och återställning =================
    @app.get("/verifiera/{token}", response_class=HTMLResponse)
    def verifiera(token: str, request: Request, db: Session = Depends(get_db)):
        db.info["ip"] = h.klient_ip(request)
        user = konto.verifiera_epost(db, token)
        if user is None:
            return _publik(request, "meddelande.html", 400, rubrik="Länken fungerar inte",
                           text="Länken är ogiltig, redan använd eller har gått ut. Logga in och "
                                "begär en ny under Konto och säkerhet.")
        return _publik(request, "meddelande.html", rubrik="E-postadressen är bekräftad",
                       text=f"Tack! {user.email} är nu bekräftad.", lank="/dashboard", lanktext="Till översikten")

    glomt_forsok: dict[str, list[float]] = {}

    @app.get("/glomt-losenord", response_class=HTMLResponse)
    def glomt_form(request: Request):
        return _publik(request, "glomt.html", skickat=False)

    @app.post("/glomt-losenord")
    async def glomt_post(request: Request, db: Session = Depends(get_db), email: str = Form(""),
                         csrf_token: str = Form("")):
        if not _pre_csrf_ok(request, csrf_token):
            return _publik(request, "glomt.html", 400, skickat=False,
                           error="Formuläret hade gått ut. Försök igen.")
        ip = h.klient_ip(request)
        nu = time.time()
        forsok = [t for t in glomt_forsok.get(ip, []) if nu - t < 900]
        if len(forsok) >= MAX_GLOMT_PER_IP:
            return _publik(request, "glomt.html", 429, skickat=False,
                           error="För många försök. Vänta en kvart och försök igen.")
        glomt_forsok[ip] = forsok + [nu]
        for k in [k for k, v in glomt_forsok.items() if not v or nu - v[-1] > 900]:
            glomt_forsok.pop(k, None)
        # Samma svar oavsett om adressen finns: annars kan vem som helst testa
        # vilka adresser som har konto hos oss.
        konto.begar_aterstallning(db, email, ip=ip)
        return _publik(request, "glomt.html", skickat=True)

    @app.get("/aterstall/{token}", response_class=HTMLResponse)
    def aterstall_form(token: str, request: Request, db: Session = Depends(get_db)):
        user = konto.anvand_engangstoken(db, token, "aterstall", forbruka=False)
        if user is None:
            return _publik(request, "meddelande.html", 400, rubrik="Länken fungerar inte",
                           text="Länken är ogiltig, redan använd eller har gått ut. Begär en ny.",
                           lank="/glomt-losenord", lanktext="Begär ny länk")
        return _publik(request, "aterstall.html", token=token, error=None)

    @app.post("/aterstall/{token}")
    async def aterstall_post(token: str, request: Request, db: Session = Depends(get_db),
                             csrf_token: str = Form(""), nytt: str = Form(""), nytt_igen: str = Form("")):
        if not _pre_csrf_ok(request, csrf_token):
            return _publik(request, "aterstall.html", 400, token=token,
                           error="Formuläret hade gått ut. Försök igen.")
        db.info["ip"] = h.klient_ip(request)
        try:
            if nytt != nytt_igen:
                raise ValidationError("De två lösenorden är inte lika")
            konto.aterstall_losenord(db, token, nytt)
        except ValidationError as e:
            db.rollback()
            return _publik(request, "aterstall.html", 400, token=token, error=str(e))
        resp = _publik(request, "meddelande.html", rubrik="Lösenordet är ändrat",
                       text="Du kan nu logga in med ditt nya lösenord. Alla tidigare "
                            "inloggningar har loggats ut.", lank="/login", lanktext="Logga in")
        resp.delete_cookie(settings.session_cookie)
        return resp

    # ================= medlemmar och inbjudningar =================
    @app.get("/org/medlemmar", response_class=HTMLResponse)
    def medlemmar_sida(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = h.org_of(db, user)
        return _sida(request, data, "medlemmar.html", user=user, org=org, nav="medlemmar",
                     medlemmar=konto.medlemmar(db, org.id),
                     inbjudningar=konto.vantande_inbjudningar(db, org.id) if request.state.roll == "agare" else [],
                     error=None, form={})

    def _medlemmar_fel(request, data, user, db, fel, form=None):
        org = h.org_of(db, user)
        return _sida(request, data, "medlemmar.html", 400, user=user, org=org, nav="medlemmar",
                     medlemmar=konto.medlemmar(db, org.id), inbjudningar=konto.vantande_inbjudningar(db, org.id),
                     error=fel, form=form or {})

    @app.post("/org/medlemmar/bjud-in")
    async def bjud_in(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                      csrf_token: str = Form(""), email: str = Form(""), roll: str = Form("bokforare")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/org/medlemmar?msg=csrf", 303)
        try:
            konto.bjud_in(db, user.organization_id, user, email, roll)
        except ValidationError as e:
            db.rollback()
            return _medlemmar_fel(request, data, user, db, str(e), {"email": email, "roll": roll})
        return RedirectResponse("/org/medlemmar?msg=medlem_inbjuden", 303)

    @app.post("/org/medlemmar/{uid:int}/roll")
    async def andra_roll(uid: int, request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                         csrf_token: str = Form(""), roll: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/org/medlemmar?msg=csrf", 303)
        try:
            konto.andra_roll(db, user.organization_id, user, uid, roll)
        except ValidationError as e:
            db.rollback()
            return _medlemmar_fel(request, data, user, db, str(e))
        return RedirectResponse("/org/medlemmar?msg=roll_andrad", 303)

    @app.post("/org/medlemmar/{uid:int}/ta-bort")
    async def ta_bort(uid: int, request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                      csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/org/medlemmar?msg=csrf", 303)
        try:
            konto.ta_bort_medlem(db, user.organization_id, user, uid)
        except ValidationError as e:
            db.rollback()
            return _medlemmar_fel(request, data, user, db, str(e))
        return RedirectResponse("/org/medlemmar?msg=medlem_borttagen", 303)

    @app.post("/org/inbjudningar/{iid:int}/aterkalla")
    async def aterkalla(iid: int, request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                        csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/org/medlemmar?msg=csrf", 303)
        try:
            konto.aterkalla_inbjudan(db, user.organization_id, user, iid)
        except ValidationError as e:
            db.rollback()
            return _medlemmar_fel(request, data, user, db, str(e))
        return RedirectResponse("/org/medlemmar?msg=inbjudan_aterkallad", 303)

    @app.post("/org/byt/{org_id:int}")
    async def byt_foretag(org_id: int, request: Request, login=Depends(require_login),
                          db: Session = Depends(get_db), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/dashboard?msg=csrf", 303)
        try:
            konto.byt_foretag(db, user, org_id)
        except ValidationError:
            db.rollback()
            # samma svar som för ett företag som inte finns: avslöjar inget
            return render(request, "error.html", ctx(request, data, user=user, org=h.org_of(db, user),
                                                     title="Företaget finns inte",
                                                     text="Du är inte medlem i det företaget."), 404)
        return RedirectResponse("/dashboard?msg=foretag_bytt", 303)

    def _inbjudan_sida(request, db, token, status=200, **kw):
        inb = konto.hamta_inbjudan(db, token)
        if inb is None:
            return _publik(request, "meddelande.html", 400, rubrik="Inbjudan fungerar inte",
                           text="Inbjudan är ogiltig, redan använd, återkallad eller har gått ut. "
                                "Be den som bjöd in dig att skicka en ny.")
        data = session_of(request) or {}
        inloggad = db.get(models.User, data["uid"]) if h.session_ok(db, data) else None
        finns = db.scalar(select(models.User).where(models.User.email == inb.email)) is not None
        resp = _publik(request, "inbjudan.html", status, inb=inb, token=token, inloggad=inloggad,
                       konto_finns=finns, session_data=data, **kw)
        return resp

    @app.get("/inbjudan/{token}", response_class=HTMLResponse)
    def inbjudan(token: str, request: Request, db: Session = Depends(get_db)):
        return _inbjudan_sida(request, db, token, error=None)

    @app.post("/inbjudan/{token}")
    async def inbjudan_post(token: str, request: Request, db: Session = Depends(get_db),
                            csrf_token: str = Form(""), losenord: str = Form(""),
                            losenord_igen: str = Form(""), namn: str = Form("")):
        if not _pre_csrf_ok(request, csrf_token):
            return _inbjudan_sida(request, db, token, 400, error="Formuläret hade gått ut. Försök igen.")
        inb = konto.hamta_inbjudan(db, token)
        if inb is None:
            return _inbjudan_sida(request, db, token, 400)
        db.info["ip"] = h.klient_ip(request)
        data = session_of(request) or {}
        inloggad = db.get(models.User, data["uid"]) if h.session_ok(db, data) else None
        try:
            if inloggad is not None:
                konto.acceptera_inbjudan(db, inb, inloggad)
                return RedirectResponse("/dashboard?msg=valkommen", 303)
            if db.scalar(select(models.User).where(models.User.email == inb.email)):
                raise ValidationError("Det finns redan ett konto för adressen. Logga in och öppna länken igen.")
            if losenord != losenord_igen:
                raise ValidationError("De två lösenorden är inte lika")
            konto.kontrollera_nytt_losenord(losenord, inb.email)
            from .security import hash_password
            ny = models.User(email=inb.email, password_hash=hash_password(losenord),
                             organization_id=inb.organization_id, namn=(namn or "").strip()[:200] or None,
                             skapad_at=konto.nu())
            db.add(ny)
            db.flush()
            logg.logga(db, "konto_skapat", inb.organization_id, user_id=ny.id, text=f"{ny.email} via inbjudan")
            konto.acceptera_inbjudan(db, inb, ny)
            sid = h.ny_session(db, ny, request)
            db.commit()
        except ValidationError as e:
            db.rollback()
            return _inbjudan_sida(request, db, token, 400, error=str(e))
        resp = RedirectResponse("/dashboard?msg=valkommen", 303)
        h.satt_sessionskaka(resp, ny, sid)
        resp.delete_cookie("bokfor_pre_csrf")
        return resp

    # ================= ändringslogg =================
    def _logg_filter(request: Request):
        q = request.query_params
        def datum(v):
            try:
                return dt.date.fromisoformat(v) if v else None
            except ValueError:
                return None
        kategori = q.get("kategori", "")
        try:
            uid = int(q.get("anvandare") or 0) or None
        except ValueError:
            uid = None
        try:
            sida = max(1, min(int(q.get("sida") or 1), 10_000))
        except ValueError:
            sida = 1
        return dict(typ=q.get("typ") if q.get("typ") in logg.TYPER else None, user_id=uid,
                    sakerhet={"sakerhet": True, "bokforing": False}.get(kategori),
                    fran=datum(q.get("fran")), till=datum(q.get("till")), sida=sida)

    @app.get("/org/logg", response_class=HTMLResponse)
    def logg_sida(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = h.org_of(db, user)
        f = _logg_filter(request)
        rader, totalt = logg.handelser(db, org.id, **f)
        kedja = logg.verifiera_kedja(db, org.id) if request.query_params.get("kontrollera") else None
        filterparam = {k: v for k, v in request.query_params.items() if k not in ("sida", "kontrollera") and v}
        return _sida(request, data, "logg.html", user=user, org=org, nav="logg", rader=rader, totalt=totalt,
                     sida=f["sida"], per_sida=50, typer=logg.TYPER, medlemmar=konto.medlemmar(db, org.id),
                     filter=request.query_params, filterparam=urlencode(filterparam), kedja=kedja)

    @app.get("/org/logg.csv")
    def logg_csv(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        from .export import _csv_sakert
        user, _ = login
        org = h.org_of(db, user)
        f = _logg_filter(request)
        f.pop("sida", None)
        rader, _ = logg.handelser(db, org.id, **f, sida=1, per_sida=100_000)
        bio = io.StringIO()
        w = csv.writer(bio, delimiter=";", lineterminator="\n")
        w.writerow(["id", "tid_utc", "handelse", "anvandare", "objekt", "text", "ip", "hash"])
        for r in rader:
            w.writerow([_csv_sakert(v) for v in [
                r.id, r.tid.isoformat(sep=" ", timespec="seconds"), logg.TYPER.get(r.typ, r.typ),
                r.user.email if r.user else "", f"{r.objekt_typ} {r.objekt_id}" if r.objekt_typ else "",
                r.text, r.ip or "", r.hash]])
        return Response(bio.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="andringslogg-{org.id}.csv"'})


def _kort_ua(ua: str | None) -> str:
    """'Mozilla/5.0 (Windows NT 10.0; ...) Chrome/129 ...' -> 'Chrome på Windows'."""
    ua = ua or ""
    webblasare = next((n for n, k in [("Edge", "Edg/"), ("Chrome", "Chrome/"), ("Firefox", "Firefox/"),
                                      ("Safari", "Safari/")] if k in ua), "Okänd webbläsare")
    system = next((n for n, k in [("Windows", "Windows"), ("macOS", "Mac OS"), ("iPhone", "iPhone"),
                                  ("Android", "Android"), ("Linux", "Linux")] if k in ua), "")
    return f"{webblasare} på {system}" if system else webblasare
