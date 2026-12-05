"""FastAPI-app: auth, verifikationer, rapporter, kontoplan.

Frontend: server-renderade Jinja-sidor i en gemensam app-layout (base.html)
med htmx `hx-boost` för snabb navigering. Allt JS ligger i /static/app.js
(inga inline-skript -> strikt CSP).
"""
from __future__ import annotations

import datetime as dt
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import bankimport, models, moms_ui, smart, underlag as underlag_mod
from . import export as exporter
from .config import get_settings, is_prod
from .db import init_db, make_engine, make_session_factory, synliga_konton, sync_kontoplan
from .legal_pages import load_legal
from .logg import logga
from .security import DUMMY_HASH, csrf_ok, new_csrf_token, sign_session, unsign_session
from .services import (
    KASSA_KONTON,
    MOMS_SATSER,
    ValidationError,
    EGET_KAPITAL_FORSLAG,
    RESKONTRA,
    bankrad_matchningar,
    faktura_status,
    nasta_kundfakturanummer,
    registrera_betalning,
    registrera_faktura,
    reskontra,
    reskontra_sammanfattning,
    TILLGANG_KATEGORIER,
    avskrivningar_att_bokfora,
    avskrivningsplan,
    bokfor_arets_avskrivningar,
    bokfor_momsbetalning,
    bokfor_momsredovisning,
    moms_redovisningskonto_saldo,
    momsperioder_status,
    skapa_tillgang,
    tillgangar,
    PERIODISERING_TYPER,
    aterfor_periodisering_post,
    forfallna_periodiseringar,
    periodisering_status,
    periodiseringar,
    skapa_periodisering,
    till_ore,
    annulera,
    ar_sparrat,
    balansrakning,
    bokfor_arets_resultat,
    bokslut_status,
    oppna_ar,
    sparra_ar,
    create_verifikation,
    kassaflode,
    konto_historik,
    konto_saldon,
    momsrapport,
    nyckeltal,
    resultatrapport,
    sparrade_ar,
)

async def _las_begransat(upload: Any, max_bytes: int) -> bytes | None:
    """Läser en uppladdad fil i block och avbryter över taket.

    Utan taket kan vem som helst skicka en flera gigabyte stor fil och fylla
    serverns minne (`await upload.read()` läser allt). Returnerar None när
    filen är för stor."""
    bitar: list[bytes] = []
    lasta = 0
    while True:
        bit = await upload.read(64 * 1024)
        if not bit:
            break
        lasta += len(bit)
        if lasta > max_bytes:
            return None
        bitar.append(bit)
    return b"".join(bitar)


MAX_IMPORT_BYTES = 25 * 1024 * 1024   # SIE- och bankfiler


BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def se(ore) -> str:
    """Öre -> svensk kronsträng med tusentalsavgränsare: -150 -> '-1,50'."""
    if ore is None:
        return "0,00"
    ore = int(ore)
    sign = "-" if ore < 0 else ""
    ore = abs(ore)
    return sign + f"{ore // 100:,}".replace(",", " ") + f",{ore % 100:02d}"


def tal(varde, decimaler: int = 2) -> str:
    """Kvot/nyckeltal (float) -> '1,55'. None -> '–'."""
    if varde is None:
        return "–"
    return f"{varde:.{decimaler}f}".replace(".", ",")


def procent(varde) -> str:
    if varde is None:
        return "–"
    return f"{varde * 100:.1f} %".replace(".", ",")


def dk(ore) -> str:
    """Saldo utan minustecken: '1 250,00 D' (debet) / '1 250,00 K' (kredit)."""
    ore = int(ore or 0)
    if ore == 0:
        return "0,00"
    return f"{se(abs(ore))} {'D' if ore > 0 else 'K'}"


def filstorlek(bytes_: int) -> str:
    """Filstorlek i svensk form: 356 B, 12 kB, 1,4 MB."""
    b = int(bytes_ or 0)
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.0f} kB"
    return f"{b / (1024 * 1024):.1f}".replace(".", ",") + " MB"


templates.env.filters["filstorlek"] = filstorlek
templates.env.filters["se"] = se
templates.env.filters["dk"] = dk
templates.env.filters["tal"] = tal
templates.env.filters["procent"] = procent

# Flash-meddelanden via ?msg=<nyckel>. Endast fördefinierade texter (ingen reflektion av indata).
MEDDELANDEN = {
    "sparad": ("ok", "Verifikationen är bokförd."),
    "annullerad": ("ok", "Verifikationen är annullerad. En motverifikation har skapats."),
    "annullering_nekad": ("error", "Kunde inte annullera: året är spärrat eller verifikationen redan annullerad."),
    "installningar": ("ok", "Inställningarna är sparade."),
    "konto_skapat": ("ok", "Kontot är tillagt."),
    "konto_nummer": ("error", "Kontonumret måste vara fyra siffror (1000–9999)."),
    "konto_finns": ("error", "Kontonumret finns redan i kontoplanen."),
    "konto_namn": ("error", "Kontot behöver ett namn."),
    "bankrad_raderad": ("ok", "Bankraden är borttagen."),
    "csrf": ("error", "Sessionen hade gått ut. Försök igen."),
    "resultat_bokfort": ("ok", "Årets resultat är bokfört mot eget kapital."),
    "ar_last": ("ok", "Året är låst. Inga verifikationer kan längre dateras till året."),
    "ar_oppnat": ("ok", "Året är öppnat igen."),
    "las_kraver_resultat": ("error", "Bokför årets resultat innan året låses."),
    "periodisering_skapad": ("ok", "Periodiseringen är bokförd."),
    "tillgang_skapad": ("ok", "Tillgången är registrerad."),
    "faktura_skapad": ("ok", "Fakturan är bokförd och ligger i reskontran."),
    "betalning_skapad": ("ok", "Betalningen är bokförd."),
    "avskrivningar_bokforda": ("ok", "Årets avskrivningar är bokförda."),
    "moms_redovisad": ("ok", "Momsen för perioden är förd till 2650 Redovisningskonto för moms."),
    "moms_betald": ("ok", "Betalningen är bokförd mot 2650."),
    "periodisering_aterford": ("ok", "Periodiseringen är återförd."),
    "periodiseringar_aterforda": ("ok", "De förfallna periodiseringarna är återförda."),
    "underlag_sparat": ("ok", "Underlaget är uppladdat."),
    "underlag_borttaget": ("ok", "Underlaget är borttaget."),
    "konto_for_manga": ("error", "Du har nått taket för egna konton. Kontakta oss om du behöver fler."),
}

MAX_EGNA_KONTON = 100

MANADER = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]


def moms_perioder(ar: int, period_typ: str) -> list[dict]:
    """Momsperioder för året enligt organisationens redovisningsperiod."""
    out = []
    if period_typ == "manads":
        for m in range(1, 13):
            fran = dt.date(ar, m, 1)
            till = (dt.date(ar + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
            out.append({"key": f"m{m}", "namn": f"{MANADER[m - 1]} {ar}", "fran": fran, "till": till})
    else:
        for q in range(1, 5):
            fran = dt.date(ar, 3 * q - 2, 1)
            till = dt.date(ar + (q == 4), (3 * q) % 12 + 1, 1) - dt.timedelta(days=1)
            out.append({"key": f"q{q}", "namn": f"Kvartal {q} {ar}", "fran": fran, "till": till})
    return out


def _parse_konto(val: object) -> str:
    """'1930', '1930 Bank' -> '1930'. Tangentbordsinmatning kan innehålla namnet."""
    m = re.match(r"\s*(\d{4})\b", str(val or ""))
    return m.group(1) if m else str(val or "").strip()


# Rimliga gränser för tal som kommer utifrån. Ett räkenskapsår utanför
# MIN_AR..MAX_AR är alltid ett fel, och id:n över MAX_ID kan inte finnas i
# databasen (SQLite lagrar heltal i 64 bitar).
MIN_AR, MAX_AR = 1900, 2100
MAX_ID = 2**53


def _orimlig_parameter(request) -> str | None:
    """Returnerar ett felmeddelande om sökvägen eller frågesträngen innehåller
    ett tal som är orimligt. Utan den här kontrollen blir t.ex.
    /konton/99999999999999999999 och /rapporter?ar=9999 ett 500-fel."""
    for segment in request.url.path.split("/"):
        if segment.isdigit() and (len(segment) > 12 or int(segment) > MAX_ID):
            return "Adressen innehåller ett ogiltigt nummer."
    for nyckel, varde in request.query_params.items():
        if not varde or len(varde) > 40:
            continue
        if nyckel in ("ar", "year", "fran_ar", "till_ar"):
            try:
                n = int(varde)
            except ValueError:
                continue
            if not MIN_AR <= n <= MAX_AR:
                return f"Räkenskapsåret måste ligga mellan {MIN_AR} och {MAX_AR}."
        elif nyckel.endswith("id") or nyckel in ("nummer", "konto", "bankrad", "sparad", "vid"):
            if varde.lstrip("-").isdigit() and abs(int(varde)) > MAX_ID:
                return "Adressen innehåller ett ogiltigt nummer."
    return None


MAX_RADER = 200          # en verifikation med fler rader än så är inte en verifikation
MAX_RAD_INDEX = 10_000   # UI:t numrerar från 0; allt över detta är påhittat


def _parse_rader(form) -> list[dict]:
    """Läser rad_<n>_* ur formuläret.

    Indexet kommer från klienten, så det måste begränsas: utan tak kunde ett
    enda fält (rad_10000000000_konto) få servern att loopa i timmar och blockera
    hela händelseloopen. Vi läser därför bara de index som faktiskt finns i
    formuläret, i stigande ordning, och stoppar vid MAX_RADER."""
    rader = []
    index = sorted({
        int(m.group(1))
        for k in form
        if (m := re.match(r"rad_(\d{1,5})_konto$", k)) and int(m.group(1)) <= MAX_RAD_INDEX
    })
    for i in index[:MAX_RADER]:
        if f"rad_{i}_konto" in form and str(form.get(f"rad_{i}_konto", "")).strip():
            rader.append(
                {
                    "konto_nummer": _parse_konto(form.get(f"rad_{i}_konto")),
                    "debet": form.get(f"rad_{i}_debet", ""),
                    "kredit": form.get(f"rad_{i}_kredit", ""),
                    "moms_sats": form.get(f"rad_{i}_moms", "") or None,
                    "brutto": bool(form.get(f"rad_{i}_brutto")),
                }
            )
    return rader


def create_app(database_url: str | None = None) -> FastAPI:
    settings = get_settings()
    engine = make_engine(database_url or settings.database_url)
    init_db(engine)
    sync_kontoplan(engine)
    SessionLocal = make_session_factory(engine)
    # openapi_url=None: schemat listar annars alla rutter och fältnamn för vem som helst
    app = FastAPI(title="Saldoboken", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    def get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def session_of(request: Request) -> dict | None:
        tok = request.cookies.get(settings.session_cookie)
        return unsign_session(tok) if tok else None

    def _sessionsrad(db: Session, data: dict | None) -> models.LoginSession | None:
        """Sessionsraden som kakan pekar på, om den finns och inte gått ut.

        Utgången kontrolleras HÄR, på servern, och inte bara i den signerade
        kakan: annars räcker det att komma över signeringsnyckeln för att
        förlänga en fångad session hur länge som helst."""
        if not data or not data.get("sid"):
            return None
        rad = db.get(models.LoginSession, str(data["sid"])[:64])
        if rad is None or rad.user_id != data.get("uid"):
            return None
        skapad = rad.created_at.replace(tzinfo=None) if rad.created_at else None
        if skapad and skapad < dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(seconds=settings.session_max_age):
            db.delete(rad)
            db.commit()
            return None
        return rad

    def session_ok(db: Session, data: dict | None) -> bool:
        """Kakan pekar på en giltig, färdigautentiserad session."""
        rad = _sessionsrad(db, data)
        return rad is not None and rad.mfa_ok != 0

    def optional_login(request: Request, db: Session = Depends(get_db)) -> tuple[models.User | None, dict]:
        """För publika sidor: inloggad användare (om någon) + sessionsdata för CSRF.
        En session som väntar på tvåfaktorskoden räknas som utloggad."""
        data = session_of(request) or {}
        if not session_ok(db, data):
            return None, {}
        return db.get(models.User, data["uid"]), data

    # Rollkontrollen görs här, centralt, i stället för i varje rutt: allt som
    # inte är GET/HEAD ändrar något. Läsbehöriga får bara ändra sitt eget konto.
    ALLTID_TILLATET_ATT_ANDRA = ("/konto/", "/logout", "/org/byt/")
    BARA_AGARE = (re.compile(r"^/org/medlemmar(/|$)"), re.compile(r"^/org/inbjudningar/"),
                  re.compile(r"^/organisations$"), re.compile(r"^/bokslut/\d+/oppna$"))

    def require_login(request: Request, db: Session = Depends(get_db)):
        from . import konto
        data = session_of(request) or {}
        rad = _sessionsrad(db, data)
        if rad is None:
            raise LoginRedirect()
        if rad.mfa_ok == 0:
            raise TvafaktorKravs()
        user = db.get(models.User, rad.user_id)
        if user is None:
            raise LoginRedirect()
        # Behörigheten kommer från medlemskapet, aldrig från users.organization_id.
        m = konto.medlemskap(db, user.id, user.organization_id)
        if m is None:
            annat = db.scalar(select(models.Medlemskap).where(models.Medlemskap.user_id == user.id)
                              .order_by(models.Medlemskap.id))
            if annat is None:
                raise IngenAtkomst()
            user.organization_id = annat.organization_id
            db.commit()
            m = annat
        sokvag = request.url.path
        if request.method not in ("GET", "HEAD") and not sokvag.startswith(ALLTID_TILLATET_ATT_ANDRA):
            if m.roll == "las":
                raise Behorighet("Du har läsbehörighet i det här företaget och kan inte ändra något.")
            if m.roll != "agare" and any(p.match(sokvag) for p in BARA_AGARE):
                raise Behorighet("Bara företagets ägare kan göra det här.")
        # vem som gör ändringen, för ändringsloggen och verifikationernas skapad_av
        db.info.update(user_id=user.id, ip=_klient_ip(request), org_id=user.organization_id, roll=m.roll)
        request.state.roll = m.roll
        request.state.foretag = konto.foretag_for(db, user)
        request.state.email_ej_verifierad = not user.email_verifierad
        request.state.anvandare = user
        nu_ = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        if rad.senast_sedd is None or rad.senast_sedd < nu_ - dt.timedelta(minutes=5):
            rad.senast_sedd = nu_
            db.commit()
        return user, data

    class LoginRedirect(Exception):
        pass

    class TvafaktorKravs(Exception):
        pass

    class IngenAtkomst(Exception):
        pass

    class Behorighet(Exception):
        pass

    @app.exception_handler(LoginRedirect)
    def _to_login(request: Request, exc: LoginRedirect):
        if request.headers.get("hx-request"):
            # htmx följer inte 303 till en helsida på ett snyggt sätt: be om full omladdning
            return Response(status_code=204, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", 303)

    @app.exception_handler(TvafaktorKravs)
    def _till_tvafaktor(request: Request, exc: TvafaktorKravs):
        if request.headers.get("hx-request"):
            return Response(status_code=204, headers={"HX-Redirect": "/login/2fa"})
        return RedirectResponse("/login/2fa", 303)

    @app.exception_handler(IngenAtkomst)
    def _ingen_atkomst(request: Request, exc: IngenAtkomst):
        return render(request, "error.html",
                      {"session_data": session_of(request) or {}, "flash": None, "nav": "",
                       "title": "Du har inte åtkomst till något företag",
                       "text": "Du har tagits bort från företaget du var medlem i. Be en ägare "
                               "bjuda in dig igen, eller logga ut."}, 403)

    @app.exception_handler(Behorighet)
    def _behorighet(request: Request, exc: Behorighet):
        return render(request, "error.html",
                      {"session_data": session_of(request) or {}, "flash": None, "nav": "",
                       "title": "Du saknar behörighet", "text": str(exc)}, 403)

    def ctx(request: Request, data: dict | None, **kw):
        msg = MEDDELANDEN.get(request.query_params.get("msg", ""))
        base = {"session_data": data or {}, "csrf_token": new_csrf_token(), "flash": msg, "nav": "",
                # satta av require_login; saknas på publika sidor
                "roll": getattr(request.state, "roll", None),
                "roller": models.ROLLER,
                "foretag_lista": getattr(request.state, "foretag", []),
                "email_ej_verifierad": getattr(request.state, "email_ej_verifierad", False)}
        base.update(kw)
        return base

    def render(request: Request, name: str, variables: dict, status_code: int = 200):
        return templates.TemplateResponse(request, name, variables, status_code=status_code)

    def org_of(db: Session, user: models.User) -> models.Organization:
        org = db.get(models.Organization, user.organization_id)
        assert org is not None  # auth-user refererar alltid en organisation
        return org

    def konton_for(db: Session, org_id: int) -> list[models.Konto]:
        return list(db.scalars(select(models.Konto).where(synliga_konton(org_id)).order_by(models.Konto.nummer)))

    def orgnr_upptaget(db: Session, orgnr: str | None, utom_org: int | None = None) -> bool:
        if not orgnr:
            return False
        q = select(models.Organization.id).where(models.Organization.orgnr == orgnr)
        if utom_org is not None:
            q = q.where(models.Organization.id != utom_org)
        return db.scalar(q) is not None

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # Orimliga tal i sökvägen eller frågesträngen stoppas här i stället för
        # att bli ett 500-fel längre in (SQLite kan inte binda tal över 2^63,
        # och dt.date kastar för år utanför 1–9999).
        fel = _orimlig_parameter(request)
        if fel:
            resp = render(request, "error.html",
                          ctx(request, session_of(request), user=None, org=None,
                              title="Ogiltig adress", text=fel), 400)
        else:
            resp = await call_next(request)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        # setdefault: sidor med engångslänkar i adressen sätter no-referrer själva
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if resp.headers.get("content-type", "").startswith("text/html"):
            resp.headers["Vary"] = "HX-Request"
        # no-store på ALLA svar med data, inte bara HTML: exporterna (SIE4, CSV,
        # JSON) är hela huvudboken och ska varken ligga i webbläsarens diskcache
        # eller i någon mellanliggande cache. /static är publika filer.
        if request.url.path.startswith("/static/"):
            resp.headers.setdefault("Cache-Control", "public, max-age=3600")
        else:
            resp.headers.setdefault("Cache-Control", "private, no-store")
        if is_prod(settings):
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        # allt JS är självhostat i /static (htmx + app.js): inga inline-skript, ingen CDN.
        # setdefault: svar som satt en egen, strängare policy (uppladdade underlag
        # serveras med "default-src 'none'; sandbox") får behålla sin.
        resp.headers.setdefault("Content-Security-Policy", (
            # ingen nonce: alla skript laddas med src, inga inline-skript finns
            "default-src 'self'; script-src 'self' https://analytics.vhsgreed.win; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self' https://analytics.vhsgreed.win; frame-ancestors 'none'; "
            "form-action 'self'; base-uri 'self'; object-src 'none'"
        ))
        resp.headers.setdefault("Permissions-Policy",
                                "geolocation=(), camera=(), microphone=(), payment=(), usb=()")
        resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return resp

    # ---------- health ----------
    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    # ---------- nyckeltal: publikt gratisprov (ingen inloggning) ----------
    def _nyckeltal_sida(request: Request, error: str | None = None, tack: bool = False,
                        form: dict | None = None, status: int = 200):
        """Formulärsidan äger pre-CSRF-cookien, precis som registreringssidan."""
        tok = new_csrf_token()
        resp = render(request, "nyckeltal.html",
                      ctx(request, None, csrf_token=tok, error=error, tack=tack,
                          form=form or {}), status)
        resp.set_cookie("bokfor_pre_csrf", tok, samesite="lax", httponly=True,
                        secure=is_prod(settings))
        return resp

    @app.get("/nyckeltal", response_class=HTMLResponse)
    def nyckeltal_form(request: Request):
        return _nyckeltal_sida(request)

    @app.post("/nyckeltal", response_class=HTMLResponse)
    def nyckeltal_skicka(
        request: Request,
        db: Session = Depends(get_db),
        epost: str = Form(""),
        orgnr: str = Form(""),
        webbplats: str = Form(""),
        csrf_token: str = Form(""),
    ):
        from . import nyckeltal as nk

        form = {"epost": epost, "orgnr": orgnr}
        if webbplats.strip():
            # Honungsfält ifyllt = bot. Låtsas lyckas, köa inget.
            return _nyckeltal_sida(request, tack=True)
        if not csrf_ok({"csrf": request.cookies.get("bokfor_pre_csrf", "")}, csrf_token):
            return _nyckeltal_sida(request, "Formuläret hade gått ut. Försök igen.",
                                   form=form, status=400)
        giltiga, felaktiga = nk.normalisera_orgnr(orgnr)
        if felaktiga:
            return _nyckeltal_sida(
                request,
                "Ogiltigt organisationsnummer (kontrollsiffra): " + ", ".join(felaktiga[:5]),
                form=form, status=400)
        try:
            nk.skapa_forfragan(db, epost, giltiga)
        except ValueError as e:
            return _nyckeltal_sida(request, str(e), form=form, status=400)
        return _nyckeltal_sida(request, tack=True)

    # ---------- auth ----------
    @app.get("/", response_class=HTMLResponse)
    def home(login=Depends(optional_login)):
        return RedirectResponse("/dashboard" if login[0] else "/login", 303)

    def _register_page(request: Request, error: str | None, status: int = 200, form: dict | None = None):
        """Registreringssidan äger pre-CSRF-cookien: varje rendering sätter ny token + cookie."""
        tok = new_csrf_token()
        resp = render(request, "register.html", ctx(request, None, csrf_token=tok, error=error, form=form or {},
                                                     invite_required=bool(settings.beta_invite_code)), status)
        resp.set_cookie("bokfor_pre_csrf", tok, samesite="lax", httponly=True, secure=is_prod(settings))
        return resp

    @app.get("/register", response_class=HTMLResponse)
    def register_form(request: Request):
        return _register_page(request, None)

    @app.post("/register")
    async def register(
        request: Request,
        db: Session = Depends(get_db),
        email: str = Form(""),
        password: str = Form(""),
        org_name: str = Form(""),
        orgnr: str = Form(""),
        invite_code: str = Form(""),
        accept_terms: str = Form(""),
        csrf_token: str = Form(""),
    ):
        from .security import hash_password

        form = {"email": email, "org_name": org_name, "orgnr": orgnr, "invite_code": invite_code}
        if not csrf_ok({"csrf": request.cookies.get("bokfor_pre_csrf", "")}, csrf_token):
            return _register_page(request, "Formuläret hade gått ut. Försök igen.", 400, form)
        if not accept_terms:
            return _register_page(request, "Du måste godkänna användarvillkoren och integritetspolicyn", 400, form)
        expected = os.environ.get("BOKFOR_BETA_INVITE_CODE") or settings.beta_invite_code
        if expected and invite_code.strip() != expected:
            return _register_page(request, "Ogiltig inbjudningskod", 400, form)
        email = email.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]{2,}", email):
            return _register_page(request, "Ogiltig e-postadress", 400, form)
        if len(password) < 8:
            return _register_page(request, "Lösenordet måste vara minst 8 tecken", 400, form)
        if db.scalar(select(models.User).where(models.User.email == email)):
            return _register_page(request, "E-postadressen är redan registrerad", 400, form)
        orgnr_clean = orgnr.strip() or None
        if orgnr_upptaget(db, orgnr_clean):
            return _register_page(request, "Organisationsnumret är redan registrerat. Kontakta oss om det är ditt företag.", 400, form)
        org = models.Organization(name=org_name.strip() or email, orgnr=orgnr_clean)
        db.add(org)
        db.flush()
        from . import konto
        try:
            konto.kontrollera_nytt_losenord(password, email)
        except ValidationError as e:
            db.rollback()
            return _register_page(request, str(e), 400, form)
        user = models.User(email=email, password_hash=hash_password(password), organization_id=org.id,
                           skapad_at=dt.datetime.now(dt.UTC).replace(tzinfo=None))
        db.add(user)
        db.flush()
        konto.registrera_medlemskap_vid_nytt_konto(db, user, org)
        sid = ny_session(db, user, request)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return _register_page(request, "Kontot kunde inte skapas. Försök igen.", 400, form)
        konto.skicka_verifiering(db, user)
        resp = RedirectResponse("/dashboard", 303)
        resp.set_cookie(
            settings.session_cookie,
            sign_session({"uid": user.id, "csrf": new_csrf_token(), "sid": sid}),
            httponly=True,
            samesite="lax",
            secure=is_prod(settings),
        )
        resp.delete_cookie("bokfor_pre_csrf")
        return resp

    @app.get("/momsboken/", response_class=HTMLResponse)
    def momsboken_page(request: Request, login=Depends(optional_login)):
        user, data = login
        return render(request, "momsboken.html", ctx(request, data, user=user))

    @app.get("/kvittoboken/", response_class=HTMLResponse)
    def kvittoboken_page(request: Request, login=Depends(optional_login)):
        user, data = login
        return render(request, "kvittoboken.html", ctx(request, data, user=user))

    def _login_page(request: Request, error: str | None, email: str = "", status: int = 200):
        """Renderar inloggningen och sätter en ny pre-csrf-kaka (double submit)."""
        tok = new_csrf_token()
        resp = render(request, "login.html",
                      ctx(request, None, csrf_token=tok, error=error, email=email[:200]), status)
        resp.set_cookie("bokfor_pre_csrf", tok, samesite="lax", httponly=True, secure=is_prod(settings))
        return resp

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, login=Depends(optional_login)):
        if login[0]:
            return RedirectResponse("/dashboard", 303)
        return _login_page(request, None)

    # Spärr mot lösenordsgissning. Två nycklar: avsändarens IP och e-postadressen,
    # så att ett konto skyddas även när angreppet kommer från många adresser.
    # Kontrollen körs FÖRE lösenordet verifieras — annars är spärren verkningslös
    # (den som gissar rätt slapp förut igenom trots hundratals tidigare försök).
    LOGIN_FONSTER = 900          # sekunder
    LOGIN_MAX_IP = 20            # försök per IP och fönster
    LOGIN_MAX_KONTO = 8          # försök per e-postadress och fönster
    login_failures: dict[str, list[float]] = {}

    def _klient_ip(request: Request) -> str:
        """Avsändarens IP.

        Bakom Cloudflare-tunneln ser vi 127.0.0.1 för alla besökare, så
        cf-connecting-ip används — men bara när BOKFOR_TRUSTED_IP_HEADER är satt,
        annars kan vem som helst kringgå spärren genom att skicka huvudet själv."""
        huvud = settings.trusted_ip_header
        if huvud:
            varde = request.headers.get(huvud)
            if varde:
                return varde.split(",")[0].strip()[:64]
        return request.client.host if request.client else "?"

    def _sparrad(nycklar: list[tuple[str, int]], now: float) -> bool:
        for nyckel, tak in nycklar:
            if len([t for t in login_failures.get(nyckel, []) if now - t < LOGIN_FONSTER]) >= tak:
                return True
        return False

    def _rakna_misslyckande(nycklar: list[tuple[str, int]], now: float) -> None:
        # städa bort utgångna nycklar helt, så att dict:en inte växer obegränsat
        for nyckel in [k for k, v in login_failures.items() if not v or now - v[-1] > LOGIN_FONSTER]:
            login_failures.pop(nyckel, None)
        for nyckel, _ in nycklar:
            login_failures[nyckel] = [t for t in login_failures.get(nyckel, []) if now - t < LOGIN_FONSTER] + [now]

    @app.post("/login")
    async def login(request: Request, db: Session = Depends(get_db), email: str = Form(""),
                    password: str = Form(""), csrf_token: str = Form("")):
        from .security import verify_password

        # CSRF även på inloggningen: utan den kan en angripare logga in offret på
        # sitt EGET konto (login-CSRF) och därefter läsa allt offret bokför.
        if not csrf_ok({"csrf": request.cookies.get("bokfor_pre_csrf", "")}, csrf_token):
            return _login_page(request, "Formuläret hade gått ut. Försök igen.", email, 400)

        ip = _klient_ip(request)
        epost = email.strip().lower()[:200]
        now = time.time()
        nycklar = [(f"ip:{ip}", LOGIN_MAX_IP), (f"konto:{epost}", LOGIN_MAX_KONTO)]
        if _sparrad(nycklar, now):
            return _login_page(request, "För många misslyckade försök. Vänta 15 minuter och försök igen.",
                               email, 429)
        user = db.scalar(select(models.User).where(models.User.email == epost))
        # Samma arbete oavsett om kontot finns: utan detta avslöjar svarstiden
        # (4 ms mot 280 ms) vilka e-postadresser som är registrerade.
        hash_att_prova = user.password_hash if user else DUMMY_HASH
        if verify_password(password, hash_att_prova) and user:
            from .security import behover_omhashning
            if behover_omhashning(password, user.password_hash):
                from .security import hash_password
                user.password_hash = hash_password(password)
            # Med tvåfaktor aktiverad ger lösenordet bara en halvfärdig session
            # (mfa_ok=0) som enbart släpps in på /login/2fa.
            tvafaktor_kravs = user.har_tvafaktor
            sid = ny_session(db, user, request, mfa_ok=not tvafaktor_kravs)
            db.query(models.LoginSession).filter(
                models.LoginSession.created_at < dt.datetime.now(dt.UTC) - dt.timedelta(seconds=settings.session_max_age)
            ).delete(synchronize_session=False)
            if not tvafaktor_kravs:
                user.senast_inloggad_at = dt.datetime.now(dt.UTC).replace(tzinfo=None)
                logga(db, "inloggning", user.organization_id, user_id=user.id, ip=ip)
            db.commit()
            resp = RedirectResponse("/login/2fa" if tvafaktor_kravs else "/dashboard", 303)
            satt_sessionskaka(resp, user, sid)
            return resp
        _rakna_misslyckande(nycklar, now)
        if user is not None:
            logga(db, "inloggning_misslyckad", user.organization_id, user_id=user.id, ip=ip)
            db.commit()
        return _login_page(request, "Fel e-post eller lösenord", email, 401)

    def ny_session(db: Session, user: models.User, request: Request, mfa_ok: bool = True) -> str:
        sid = new_csrf_token() + new_csrf_token()
        db.add(models.LoginSession(
            sid=sid, user_id=user.id, mfa_ok=1 if mfa_ok else 0, mfa_forsok=0,
            ip=_klient_ip(request)[:64], user_agent=(request.headers.get("user-agent") or "")[:200],
            senast_sedd=dt.datetime.now(dt.UTC).replace(tzinfo=None)))
        return sid

    def satt_sessionskaka(resp: Response, user: models.User, sid: str) -> None:
        resp.set_cookie(
            settings.session_cookie,
            sign_session({"uid": user.id, "csrf": new_csrf_token(), "sid": sid}),
            httponly=True,
            samesite="lax",
            secure=is_prod(settings),
        )

    @app.post("/logout")
    async def logout(request: Request, csrf_token: str = Form(""), db: Session = Depends(get_db)):
        if not csrf_ok(session_of(request), csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        data = session_of(request) or {}
        if data.get("sid"):
            row = db.get(models.LoginSession, str(data["sid"])[:64])
            if row:
                user = db.get(models.User, row.user_id)
                if user is not None and row.mfa_ok != 0:
                    logga(db, "utloggning", user.organization_id, user_id=user.id, ip=_klient_ip(request))
                db.delete(row)
                db.commit()
        resp = RedirectResponse("/login", 303)
        resp.delete_cookie(settings.session_cookie, secure=is_prod(settings), samesite="lax")
        return resp

    # ---------- översikt ----------
    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        idag = dt.date.today()
        ar = idag.year
        alla_saldon = konto_saldon(db, org.id)
        likvida = sum(s for kn, s in alla_saldon.items() if 1900 <= kn <= 1999)
        res = resultatrapport(db, org.id, ar)
        period = next(p for p in moms_perioder(ar, org.moms_period) if p["fran"] <= idag <= p["till"])
        moms = momsrapport(db, org.id, ar, period["fran"], period["till"])
        obokforda = len(bankimport.obokforda(db, org.id))
        antal_ar = db.scalar(select(func.count(models.Verifikation.id)).where(
            models.Verifikation.organization_id == org.id, models.Verifikation.year == ar)) or 0
        senaste = db.scalars(
            select(models.Verifikation)
            .where(models.Verifikation.organization_id == org.id)
            .order_by(models.Verifikation.year.desc(), models.Verifikation.nummer.desc())
            .limit(8)
        ).all()
        senaste_vis = [(v, sum(r.debet_ore for r in v.rader)) for v in senaste]
        tal_ = nyckeltal(db, org.id, ar)
        return render(
            request,
            "dashboard.html",
            ctx(request, data, user=user, org=org, nav="oversikt", ar=ar, likvida=likvida, res=res,
                moms=moms, period=period, obokforda=obokforda, antal_ar=antal_ar,
                senaste=senaste_vis, nyckeltal=tal_),
        )

    # ---------- rapporter ----------
    # ---------- kontoöversikt ----------
    INLINE_MAX = 3  # konton med fler rader än så visas kompakt; klicka för historik

    def _ar_med_data(db: Session, org_id: int) -> list[int]:
        return sorted({y for (y,) in db.execute(select(models.Verifikation.year).where(
            models.Verifikation.organization_id == org_id)).all()}, reverse=True)

    @app.get("/konton", response_class=HTMLResponse)
    def kontooversikt(request: Request, ar: int | None = None, q: str = "",
                      login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        hist = konto_historik(db, org.id, ar)
        namn = {k.nummer: k.namn for k in db.scalars(
            select(models.Konto).where(models.Konto.nummer.in_(list(hist) or [0])))}
        q = q.strip()[:50]
        konton = [{"nummer": kn, "namn": namn.get(kn, str(kn)), **h} for kn, h in hist.items()
                  if not q or q.lower() in f"{kn} {namn.get(kn, '')}".lower()]
        return render(request, "konton.html",
                      ctx(request, data, user=user, org=org, nav="konton", konton=konton, ar=ar, q=q,
                          ar_med_data=_ar_med_data(db, org.id), inline_max=INLINE_MAX))

    @app.get("/konton/{nummer:int}", response_class=HTMLResponse)
    def konto_detalj(request: Request, nummer: int, ar: int | None = None,
                     login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        konto = db.scalar(select(models.Konto).where(models.Konto.nummer == nummer, synliga_konton(org.id)))
        if konto is None:
            return render(request, "error.html", ctx(request, data, user=user, org=org, title="Kontot finns inte",
                                                     text=f"Konto {nummer} finns inte i din kontoplan."), 404)
        h = konto_historik(db, org.id, ar, nummer).get(nummer, {"rader": [], "debet": 0, "kredit": 0, "saldo": 0})
        return render(request, "konto_detalj.html",
                      ctx(request, data, user=user, org=org, nav="konton", konto=konto, h=h, ar=ar,
                          ar_med_data=_ar_med_data(db, org.id)))

    RAPPORT_VYER = ("resultat", "balans", "moms", "kassa")

    @app.get("/rapporter", response_class=HTMLResponse)
    def rapporter(request: Request, ar: int | None = None, vy: str = "resultat", period: str = "",
                  login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        org_id = org.id
        ar = ar or dt.date.today().year
        vy = vy if vy in RAPPORT_VYER else "resultat"
        ar_med_data = sorted({y for (y,) in db.execute(select(models.Verifikation.year).where(
            models.Verifikation.organization_id == org_id)).all()} | {dt.date.today().year}, reverse=True)
        perioder = moms_perioder(ar, org.moms_period)
        vald_period = next((p for p in perioder if p["key"] == period), None)
        v: dict[str, Any] = {"res": None, "bal": None, "moms": None, "kassa": None}
        # alla vyer räknas (billigt i MVP-skala) — tabbarna är då bara presentation och
        # textsökningar i testerna hittar innehållet oavsett vy
        v["res"] = resultatrapport(db, org_id, ar)
        v["bal"] = balansrakning(db, org_id, ar)
        v["moms"] = momsrapport(db, org_id, ar,
                                vald_period["fran"] if vald_period else None,
                                vald_period["till"] if vald_period else None)
        kassa_rows, kassa_saldo = kassaflode(db, org_id, ar)
        v["kassa"] = kassa_rows
        kassa_ib = sum(s for kn, s in konto_saldon(db, org_id, till_ar=ar - 1).items() if kn in KASSA_KONTON)
        return render(
            request,
            "rapporter.html",
            ctx(request, data, user=user, org=org, nav="rapporter", ar=ar, vy=vy, ar_med_data=ar_med_data,
                perioder=perioder, vald_period=vald_period, kassa_saldo=kassa_saldo, kassa_ib=kassa_ib,
                **v),
        )

    @app.get("/export/sie4")
    def export_sie4(ar: int | None = None, login=Depends(require_login)):
        """Äldre länk: använder nu samma (SIE 4B-korrekta) exportör som /org/export/sie4."""
        return RedirectResponse(f"/org/export/sie4?year={ar or dt.date.today().year}", 303)

    # ---------- export (docs/feature-export-spec.md) ----------
    @app.get("/org/export/sie4")
    def export_sie4_v2(year: int | None = None, login=Depends(require_login), db: Session = Depends(get_db)):
        user, _ = login
        data = exporter.collect(db, user.organization_id)
        text = exporter.render_sie4(data, year)
        fname = f"saldoboken-sie4-{year or 'alla'}.se"
        logga(db, "export", user.organization_id, text=f"SIE4 {year or 'alla år'}")
        db.commit()
        return Response(
            content=text.encode("cp437", errors="replace"),
            media_type="text/plain; charset=cp437",  # SIE #FORMAT PC8 = CP437
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.get("/org/export/csv")
    def export_csv(year: int | None = None, login=Depends(require_login), db: Session = Depends(get_db)):
        user, _ = login
        data = exporter.collect(db, user.organization_id)
        fname = f"saldoboken-csv-{year or 'alla'}.zip"
        logga(db, "export", user.organization_id, text=f"CSV {year or 'alla år'}")
        db.commit()
        return Response(
            content=exporter.render_csv_zip(data, year),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.get("/org/export/json")
    def export_json(year: int | None = None, login=Depends(require_login), db: Session = Depends(get_db)):
        user, _ = login
        data = exporter.collect(db, user.organization_id)
        fname = f"saldoboken-{year or 'alla'}.json"
        logga(db, "export", user.organization_id, text=f"JSON {year or 'alla år'}")
        db.commit()
        return Response(
            content=exporter.render_json(data, year),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.get("/org/import", response_class=HTMLResponse)
    def import_export_hub(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        ar_med_data = sorted({y for (y,) in db.execute(select(models.Verifikation.year).where(
            models.Verifikation.organization_id == org.id)).all()}, reverse=True)
        return render(request, "import_export.html",
                      ctx(request, data, user=user, org=org, nav="import", ar_med_data=ar_med_data))

    @app.get("/org/import/sie4", response_class=HTMLResponse)
    def import_sie4_form(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        return render(request, "import_result.html",
                      ctx(request, data, user=user, org=org_of(db, user), nav="import", error=None, summary=None))

    @app.post("/org/import/sie4")
    async def import_sie4_route(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        upload: Any = form.get("sie_file")
        c = dict(user=user, org=org, nav="import")
        if upload is None or not getattr(upload, "filename", ""):
            return render(request, "import_result.html", ctx(request, data, error="Ingen fil vald", summary=None, **c), 400)
        raw = await _las_begransat(upload, MAX_IMPORT_BYTES)
        if raw is None:
            return render(request, "import_result.html",
                          ctx(request, data, error=f"Filen är för stor (max {MAX_IMPORT_BYTES // (1024 * 1024)} MB)",
                              summary=None, **c), 400)
        from .sieimport import _decode, import_sie4
        try:
            # buggfix: import_sie4 tar organisationen (inte id) — gav tidigare 500 via UI:t
            summary = import_sie4(db, org, _decode(raw))
            logga(db, "import_sie", org.id,
                  text=f"{getattr(upload, 'filename', '')[:100]}: " + ", ".join(
                      f"{k} {v}" for k, v in (summary or {}).items() if isinstance(v, int)))
            db.commit()
        except ValidationError as e:
            db.rollback()
            return render(request, "import_result.html", ctx(request, data, error=str(e), summary=None, **c), 400)
        except ValueError as e:
            db.rollback()
            return render(request, "import_result.html", ctx(request, data, error=f"Filen kunde inte tolkas: {e}", summary=None, **c), 400)
        return render(request, "import_result.html", ctx(request, data, error=None, summary=summary, **c))

    # ---------- bankimport ----------
    @app.get("/org/import/bank", response_class=HTMLResponse)
    def bank_import_form(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        return render(request, "bank_import.html",
                      ctx(request, data, user=user, org=org_of(db, user), nav="import", error=None, summary=None))

    @app.post("/org/import/bank")
    async def bank_import(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        c = dict(user=user, org=org_of(db, user), nav="import")
        upload: Any = form.get("bank_file")
        if upload is None or not getattr(upload, "filename", ""):
            return render(request, "bank_import.html", ctx(request, data, error="Ingen fil vald", summary=None, **c), 400)
        raw = await _las_begransat(upload, MAX_IMPORT_BYTES)
        if raw is None:
            return render(request, "bank_import.html",
                          ctx(request, data, error=f"Filen är för stor (max {MAX_IMPORT_BYTES // (1024 * 1024)} MB)",
                              summary=None, **c), 400)
        try:
            rows = bankimport.detect_and_parse(upload.filename, raw)
        except ValueError as e:
            return render(request, "bank_import.html", ctx(request, data, error=str(e), summary=None, **c), 400)
        except Exception as e:  # trasig xlsx etc
            return render(request, "bank_import.html", ctx(request, data, error=f"Filen kunde inte tolkas: {e}", summary=None, **c), 400)
        try:
            summary = bankimport.import_bank_rows(db, user.organization_id, rows)
        except ValueError as e:     # radtak och beloppsgräns (säkerhetsgranskningen)
            db.rollback()
            return render(request, "bank_import.html", ctx(request, data, error=str(e), summary=None, **c), 400)
        logga(db, "import_bank", user.organization_id,
              text=f"{upload.filename[:100]}: {summary.get('importerade', 0)} nya rader, "
                   f"{summary.get('dubbletter', 0)} dubbletter")
        db.commit()
        return render(request, "bank_import.html", ctx(request, data, error=None, summary=summary, **c))

    @app.get("/org/bankrader", response_class=HTMLResponse)
    def bankrader(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        rader = bankimport.obokforda(db, user.organization_id)
        matchningar = {r.id: bankrad_matchningar(db, user.organization_id, r)[:2] for r in rader}
        return render(request, "bankrader.html",
                      ctx(request, data, user=user, org=org_of(db, user), nav="bank", rader=rader,
                          matchningar=matchningar))

    @app.post("/org/bankrader/{rad_id}/matcha/{fid}")
    async def bankrad_matcha(request: Request, rad_id: int, fid: int, login=Depends(require_login),
                             db: Session = Depends(get_db), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        rad = db.get(models.BankRad, rad_id)
        f = db.get(models.ReskontraFaktura, fid)
        if (rad is None or f is None or rad.organization_id != user.organization_id
                or f.organization_id != user.organization_id or rad.verifikation_id is not None):
            return RedirectResponse("/org/bankrader", 303)
        try:
            registrera_betalning(db, f, rad.trans_datum, abs(rad.amount_ore), 1930, bankrad=rad)
        except ValidationError as e:
            db.rollback()
            rader = bankimport.obokforda(db, user.organization_id)
            return render(request, "bankrader.html",
                          ctx(request, data, user=user, org=org_of(db, user), nav="bank", rader=rader, error=str(e),
                              matchningar={r.id: bankrad_matchningar(db, user.organization_id, r)[:2] for r in rader}), 400)
        return RedirectResponse("/org/bankrader?msg=betalning_skapad", 303)

    @app.post("/org/bankrader/{rad_id}/radera")
    async def bankrad_radera(request: Request, rad_id: int, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        rad = db.get(models.BankRad, rad_id)
        if rad and rad.organization_id == user.organization_id:
            db.delete(rad)
            db.commit()
        return RedirectResponse("/org/bankrader?msg=bankrad_raderad", 303)

    # ---------- juridiska sidor ----------
    @app.get("/villkor", response_class=HTMLResponse)
    def villkor_page(request: Request, login=Depends(optional_login)):
        user, data = login
        return render(request, "legal.html", ctx(request, data, user=user, title="Användarvillkor", body=load_legal("villkor")))

    @app.get("/integritetspolicy", response_class=HTMLResponse)
    def integritetspolicy_page(request: Request, login=Depends(optional_login)):
        user, data = login
        return render(request, "legal.html", ctx(request, data, user=user, title="Integritetspolicy", body=load_legal("integritetspolicy")))

    # ---------- inställningar ----------
    @app.get("/organisations", response_class=HTMLResponse)
    def organisationsform(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        return render(request, "organisations.html",
                      ctx(request, data, user=user, org=org, nav="installningar", error=None, sparrade=sparrade_ar(db, org.id)))

    @app.post("/organisations")
    async def organisations_spara(
        request: Request,
        login=Depends(require_login),
        db: Session = Depends(get_db),
        name: str = Form(""),
        orgnr: str = Form(""),
        moms_period: str = Form("kvartal"),
        foretagsform: str = Form(""),
        csrf_token: str = Form(""),
    ):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        org = org_of(db, user)
        if foretagsform in ("ab", "ef", "hb"):
            org.foretagsform = foretagsform

        def fel(msg: str):
            return render(request, "organisations.html",
                          ctx(request, data, user=user, org=org, nav="installningar", error=msg,
                              sparrade=sparrade_ar(db, org.id)), 400)

        if moms_period not in ("manads", "kvartal"):
            return fel("Ogiltig momsperiod")
        orgnr_clean = orgnr.strip()[:20] or None  # tomt -> NULL (unik-constraint, jfr pentest H1)
        if orgnr_upptaget(db, orgnr_clean, utom_org=org.id):
            return fel("Organisationsnumret används redan av ett annat företag.")
        if name.strip():
            org.name = name.strip()[:200]
        andringar = [f"{namn}: {fore!r} → {efter!r}" for namn, fore, efter in [
            ("namn", org.name, name.strip()[:200] or org.name), ("orgnr", org.orgnr, orgnr_clean),
            ("momsperiod", org.moms_period, moms_period)] if fore != efter]
        if name.strip():
            org.name = name.strip()[:200]
        org.orgnr = orgnr_clean
        org.moms_period = moms_period
        if andringar:
            logga(db, "installningar_andrade", org.id, text="; ".join(andringar))
        db.commit()
        return RedirectResponse("/organisations?msg=installningar", 303)

    # ---------- verifikationer ----------
    @app.get("/verifikationer", response_class=HTMLResponse)
    def verifikationer(request: Request, ar: int | None = None, q: str = "",
                       login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        ar_med_data = sorted({y for (y,) in db.execute(select(models.Verifikation.year).where(
            models.Verifikation.organization_id == org.id)).all()}, reverse=True)
        query = select(models.Verifikation).where(models.Verifikation.organization_id == org.id)
        if ar:
            query = query.where(models.Verifikation.year == ar)
        q = q.strip()[:100]
        if q:
            if q.isdigit():
                query = query.where((models.Verifikation.nummer == int(q)) | models.Verifikation.text.ilike(f"%{q}%"))
            else:
                query = query.where(models.Verifikation.text.ilike(f"%{q}%"))
        ver = db.scalars(query.order_by(models.Verifikation.year.desc(), models.Verifikation.nummer.desc()).limit(500)).all()
        rows = [(v, sum(r.debet_ore for r in v.rader)) for v in ver]
        return render(request, "verifikationer.html",
                      ctx(request, data, user=user, org=org, nav="verifikationer", rows=rows,
                          ar=ar, q=q, ar_med_data=ar_med_data))

    @app.get("/verifikationer/{vid:int}", response_class=HTMLResponse)
    def verifikation_detail(vid: int, request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        ver = db.get(models.Verifikation, vid)
        if ver is None or ver.organization_id != user.organization_id:
            return render(request, "error.html", ctx(request, data, user=user, org=org_of(db, user),
                                                     title="Hittar inte verifikationen",
                                                     text="Verifikationen finns inte eller tillhör ett annat företag."), 404)
        # annulering länkar åt båda håll: originalet och motverifikationen pekar på varandra.
        # Motverifikationen är alltid den senare skapade (högre id).
        partner = db.get(models.Verifikation, ver.annulled_by_id) if ver.annulled_by_id else None
        if partner is not None and partner.id < ver.id:
            mot, annulerar = None, [partner]      # ver är motverifikationen
        else:
            mot, annulerar = partner, []          # ver är originalet (eller ej annullerad)
        fel = request.query_params.get("fel", "")[:200]
        return render(request, "verifikation_detail.html",
                      ctx(request, data, user=user, org=org_of(db, user), nav="verifikationer",
                          v=ver, mot=mot, annulerar=annulerar,
                          underlag=underlag_mod.underlag_for(db, user.organization_id, ver.id),
                          underlag_fel=fel,
                          underlag_last=ar_sparrat(db, user.organization_id, ver.datum.year)))

    # ---------- verifikationsunderlag (kvitton) ----------
    @app.post("/verifikationer/{vid:int}/underlag")
    async def underlag_upload(vid: int, request: Request, login=Depends(require_login),
                              db: Session = Depends(get_db)):
        """Ladda upp underlag. Filtypen avgörs av innehållet, inte av namnet;
        se app/underlag.py för hela resonemanget kring angreppsytan."""
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return RedirectResponse(f"/verifikationer/{vid}?msg=csrf", 303)
        ver = db.get(models.Verifikation, vid)
        if ver is None or ver.organization_id != user.organization_id:
            return PlainTextResponse("Verifikationen finns inte", 404)
        upload: Any = form.get("underlag_fil")
        if upload is None or not getattr(upload, "filename", ""):
            return RedirectResponse(f"/verifikationer/{vid}?fel=Ingen+fil+vald", 303)
        raw = await _las_begransat(upload, underlag_mod.MAX_BYTES)
        if raw is None:
            return RedirectResponse(
                f"/verifikationer/{vid}?fel=Filen+är+för+stor+(max+"
                f"{underlag_mod.MAX_BYTES // (1024 * 1024)}+MB)", 303)
        try:
            underlag_mod.spara(db, user.organization_id, ver, upload.filename, raw, user.id)
        except ValidationError as e:
            return RedirectResponse(f"/verifikationer/{vid}?{urlencode({'fel': str(e)})}", 303)
        return RedirectResponse(f"/verifikationer/{vid}?msg=underlag_sparat", 303)

    @app.get("/underlag/{uid:int}")
    def underlag_visa(uid: int, login=Depends(require_login), db: Session = Depends(get_db)):
        """Visar/laddar ner ett underlag. Filen ligger utanför webbroten och
        serveras aldrig via ett användarstyrt namn."""
        user, _ = login
        try:
            u = underlag_mod.hamta(db, user.organization_id, uid)
            p = underlag_mod.sokvag(u)
        except ValidationError:
            return PlainTextResponse("Underlaget finns inte", 404)
        if not p.is_file():
            return PlainTextResponse("Filen saknas på servern", 410)
        return FileResponse(p, headers=underlag_mod.svarshuvuden(u), media_type=u.media_typ)

    @app.post("/underlag/{uid:int}/ta-bort")
    async def underlag_ta_bort(uid: int, request: Request, login=Depends(require_login),
                               db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        try:
            u = underlag_mod.hamta(db, user.organization_id, uid)
        except ValidationError:
            return PlainTextResponse("Underlaget finns inte", 404)
        vid = u.verifikation_id
        if not csrf_ok(data, form.get("csrf_token")):
            return RedirectResponse(f"/verifikationer/{vid}?msg=csrf", 303)
        try:
            underlag_mod.ta_bort(db, user.organization_id, uid)
        except ValidationError as e:
            return RedirectResponse(f"/verifikationer/{vid}?{urlencode({'fel': str(e)})}", 303)
        return RedirectResponse(f"/verifikationer/{vid}?msg=underlag_borttaget", 303)

    # ---------- smart kontering (förslag; användaren beslutar) ----------
    @app.get("/org/suggest")
    def suggest(text: str = "", login=Depends(require_login), db: Session = Depends(get_db)):
        user, _ = login
        return {"forslag": smart.forslag(db, user.organization_id, text)}

    @app.get("/org/momsruta")
    def momsruta(konto: int | None = None, belopp: int = 0, login=Depends(require_login), db: Session = Depends(get_db)):
        """Momshjälpen: konto + bruttobelopp (öre) -> satsval med netto/moms."""
        user, _ = login
        # synliga_konton: utan filtret blev rutan ett orakel för vilka
        # kontonummer ANDRA organisationer lagt upp som egna konton
        k = db.scalar(select(models.Konto).where(
            models.Konto.nummer == konto, synliga_konton(user.organization_id))) if konto else None
        return moms_ui.ruta_data(k, belopp)

    def _ny_ctx(request, data, user, db, **kw):
        org = org_of(db, user)
        return ctx(request, data, user=user, org=org, nav="ny", konton=konton_for(db, org.id),
                   momssatser=MOMS_SATSER, kassa_konton=KASSA_KONTON, **kw)

    @app.get("/verifikationer/ny", response_class=HTMLResponse)
    def ny_verifikation(request: Request, bankrad: int | None = None, sparad: int | None = None,
                        login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        rader: list[dict] = []
        datum = dt.date.today().isoformat()
        text = ""
        bank = None
        if bankrad:
            bank = db.get(models.BankRad, bankrad)
            if bank and bank.organization_id == user.organization_id and bank.verifikation_id is None:
                datum = bank.trans_datum.isoformat()
                text = bank.text
                belopp = f"{abs(bank.amount_ore) / 100:.2f}"
                # insättning: debet bank / utbetalning: kredit bank; motraden fyller användaren i
                rader = [{"konto_nummer": "1930", "debet": belopp if bank.amount_ore > 0 else "",
                          "kredit": belopp if bank.amount_ore < 0 else "", "moms_sats": None, "brutto": False},
                         {"konto_nummer": "", "debet": belopp if bank.amount_ore < 0 else "",
                          "kredit": belopp if bank.amount_ore > 0 else "", "moms_sats": None, "brutto": False}]
            else:
                bank = None
        senast = None
        if sparad:
            v = db.get(models.Verifikation, sparad)
            if v and v.organization_id == user.organization_id:
                senast = v
        return render(request, "verifikation_ny.html",
                      _ny_ctx(request, data, user, db, error=None, datum=datum, text=text, rader=rader,
                              bankrad=bank, senast=senast))

    @app.post("/verifikationer/ny")
    async def skapa_verifikation(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        from .services import expand_moms
        rader_raw = _parse_rader(form)
        datum_str = str(form.get("datum", ""))
        try:
            datum = dt.date.fromisoformat(datum_str)
        except (TypeError, ValueError):
            # dokumenterat beteende: ogiltigt datumformat faller tillbaka på idag
            datum = dt.date.today()
        # Ett datum som 9999-12-31 är syntaktiskt giltigt men gjorde året
        # permanent synligt i rapporterna, där det sedan kraschade datumräkningen.
        if not MIN_AR <= datum.year <= MAX_AR:
            return render(request, "verifikation_ny.html",
                          _ny_ctx(request, data, user, db,
                                  error=f"Datumet måste ligga mellan {MIN_AR} och {MAX_AR}",
                                  datum=dt.date.today().isoformat(), rader=rader_raw,
                                  text=str(form.get("text", "")), bankrad=None, senast=None), 400)
        bank = None
        if form.get("bankrad_id"):
            try:
                bank = db.get(models.BankRad, int(str(form.get("bankrad_id"))))
            except (ValueError, OverflowError):
                bank = None
            if bank is None or bank.organization_id != user.organization_id or bank.verifikation_id is not None:
                bank = None
        try:
            rader = expand_moms(db, rader_raw, user.organization_id)
            ver = create_verifikation(db, user.organization_id, datum, str(form.get("text", "")), rader)
        except ValidationError as e:
            db.rollback()
            return render(
                request,
                "verifikation_ny.html",
                _ny_ctx(request, data, user, db, error=str(e), datum=datum.isoformat(),
                        text=str(form.get("text", "")), rader=rader_raw, bankrad=bank, senast=None),
                400,
            )
        if bank is not None:
            bank.verifikation_id = ver.id
            db.commit()
            return RedirectResponse(f"/org/bankrader?msg=sparad#v{ver.id}", 303)
        # batch-inmatning: tillbaka till ett tomt formulär, med kvitto på vad som sparades
        return RedirectResponse(f"/verifikationer/ny?sparad={ver.id}#v{ver.id}", 303)

    @app.post("/verifikationer/{ver_id}/annullera")
    async def annullera_post(
        request: Request,
        ver_id: int,
        login=Depends(require_login),
        db: Session = Depends(get_db),
        csrf_token: str = Form(""),
    ):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        ver = db.get(models.Verifikation, ver_id)
        msg = "annullering_nekad"
        if ver and ver.organization_id == user.organization_id and ver.annulled_by_id is None:
            try:
                annulera(db, ver)
                msg = "annullerad"
            except ValidationError:
                db.rollback()
        target = f"/verifikationer/{ver_id}" if ver and ver.organization_id == user.organization_id else "/verifikationer"
        return RedirectResponse(f"{target}?{urlencode({'msg': msg})}", 303)

    # ---------- partial: extra rad ----------
    @app.get("/partials/rad", response_class=HTMLResponse)
    def partial_rad(request: Request, index: int = 0, login=Depends(require_login)):
        return templates.TemplateResponse(
            request, "partials/rad.html", {"index": index, "rad": {}, "momssatser": MOMS_SATSER}
        )

    # ---------- bokslut ----------
    @app.get("/bokslut", response_class=HTMLResponse)
    def bokslut(request: Request, ar: int | None = None, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        ar_med_data = _ar_med_data(db, org.id)
        if ar is None:
            # förvalt: äldsta år som inte är låst (det är där jobbet finns), annars föregående år
            sparrade = set(sparrade_ar(db, org.id))
            oppna = sorted(y for y in ar_med_data if y not in sparrade and y < dt.date.today().year)
            ar = oppna[0] if oppna else dt.date.today().year - 1
        alla_ar = sorted(set(ar_med_data) | {ar, dt.date.today().year - 1, dt.date.today().year}, reverse=True)
        status = bokslut_status(db, org.id, ar)
        eget = [k for k in konton_for(db, org.id) if 2000 <= k.nummer <= 2098]
        forslag = EGET_KAPITAL_FORSLAG.get(org.foretagsform or "", 2098)
        return render(request, "bokslut.html",
                      ctx(request, data, user=user, org=org, nav="bokslut", ar=ar, alla_ar=alla_ar,
                          s=status, bal=balansrakning(db, org.id, ar), eget_konton=eget, forslag=forslag,
                          sparrade=set(sparrade_ar(db, org.id)), idag=dt.date.today()))

    @app.post("/bokslut/{ar:int}/resultat")
    async def bokslut_resultat(request: Request, ar: int, login=Depends(require_login), db: Session = Depends(get_db),
                               kapital_konto: str = Form(""), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse(f"/bokslut?ar={ar}&msg=csrf", 303)
        try:
            bokfor_arets_resultat(db, user.organization_id, ar, int(kapital_konto or 0))
        except (ValidationError, ValueError) as e:
            db.rollback()
            org = org_of(db, user)
            return render(request, "bokslut.html",
                          ctx(request, data, user=user, org=org, nav="bokslut", ar=ar,
                              alla_ar=sorted(set(_ar_med_data(db, org.id)) | {ar}, reverse=True),
                              s=bokslut_status(db, org.id, ar), bal=balansrakning(db, org.id, ar),
                              eget_konton=[k for k in konton_for(db, org.id) if 2000 <= k.nummer <= 2098],
                              forslag=EGET_KAPITAL_FORSLAG.get(org.foretagsform or "", 2098),
                              sparrade=set(sparrade_ar(db, org.id)), idag=dt.date.today(),
                              error=str(e) if isinstance(e, ValidationError) else "Välj ett konto"), 400)
        return RedirectResponse(f"/bokslut?ar={ar}&msg=resultat_bokfort", 303)

    @app.post("/bokslut/{ar:int}/las")
    async def bokslut_las(ar: int, login=Depends(require_login), db: Session = Depends(get_db),
                          csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse(f"/bokslut?ar={ar}&msg=csrf", 303)
        if bokslut_status(db, user.organization_id, ar)["ej_bokfort"] != 0:
            return RedirectResponse(f"/bokslut?ar={ar}&msg=las_kraver_resultat", 303)
        sparra_ar(db, user.organization_id, ar)
        return RedirectResponse(f"/bokslut?ar={ar}&msg=ar_last", 303)

    @app.post("/bokslut/{ar:int}/oppna")
    async def bokslut_oppna(ar: int, login=Depends(require_login), db: Session = Depends(get_db),
                            csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse(f"/bokslut?ar={ar}&msg=csrf", 303)
        oppna_ar(db, user.organization_id, ar)
        return RedirectResponse(f"/bokslut?ar={ar}&msg=ar_oppnat", 303)

    # ---------- periodiseringar ----------
    def _per_ctx(request, data, user, db, ar, **kw):
        org = org_of(db, user)
        lista = periodiseringar(db, org.id, ar)
        idag = dt.date.today()
        forsta_i_manaden = idag.replace(day=1)
        konton = konton_for(db, org.id)
        return ctx(request, data, user=user, org=org, nav="periodiseringar", ar=ar,
                   lista=[(p, periodisering_status(p)) for p in lista], typer=PERIODISERING_TYPER,
                   konton=konton, kontonamn={k.nummer: k.namn for k in konton},
                   ar_med_data=_ar_med_data(db, org.id),
                   forfallna=forfallna_periodiseringar(db, org.id, forsta_i_manaden),
                   forsta_i_manaden=forsta_i_manaden,
                   standard_datum=forsta_i_manaden - dt.timedelta(days=1), en_dag=dt.timedelta(days=1), **kw)

    @app.get("/periodiseringar", response_class=HTMLResponse)
    def periodiseringar_sida(request: Request, ar: int | None = None,
                             login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        return render(request, "periodiseringar.html", _per_ctx(request, data, user, db, ar, form={}, error=None))

    @app.post("/periodiseringar")
    async def periodisering_skapa(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        f = {k: str(form.get(k, "")) for k in ("typ", "datum", "resultat_konto", "balans_konto", "belopp",
                                                "text", "aterfor", "aterfor_datum")}
        try:
            try:
                datum = dt.date.fromisoformat(f["datum"])
            except ValueError as err:
                raise ValidationError("Ogiltigt datum") from err
            aterfor_datum = None
            if f["aterfor"]:
                try:
                    aterfor_datum = dt.date.fromisoformat(f["aterfor_datum"])
                except ValueError as err:
                    raise ValidationError("Ogiltigt datum för återföring") from err
            rk = _parse_konto(f["resultat_konto"])
            skapa_periodisering(db, user.organization_id, f["typ"], datum,
                                int(rk) if rk.isdigit() else 0,
                                int(f["balans_konto"]) if f["balans_konto"].isdigit() else 0,
                                till_ore(f["belopp"], "Belopp"), f["text"], aterfor_datum)
        except ValidationError as e:
            db.rollback()
            return render(request, "periodiseringar.html",
                          _per_ctx(request, data, user, db, None, form=f, error=str(e)), 400)
        return RedirectResponse("/periodiseringar?msg=periodisering_skapad", 303)

    @app.post("/periodiseringar/{pid:int}/aterfor")
    async def periodisering_aterfor(request: Request, pid: int, login=Depends(require_login),
                                    db: Session = Depends(get_db), datum: str = Form(""), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        per = db.get(models.Periodisering, pid)
        if per is None or per.organization_id != user.organization_id:
            return RedirectResponse("/periodiseringar", 303)
        try:
            aterfor_periodisering_post(db, per, dt.date.fromisoformat(datum) if datum else per.datum + dt.timedelta(days=1))
        except (ValidationError, ValueError) as e:
            db.rollback()
            return render(request, "periodiseringar.html",
                          _per_ctx(request, data, user, db, None, form={},
                                   error=str(e) if isinstance(e, ValidationError) else "Ogiltigt datum"), 400)
        return RedirectResponse("/periodiseringar?msg=periodisering_aterford", 303)

    @app.post("/periodiseringar/aterfor-forfallna")
    async def periodisering_aterfor_alla(request: Request, login=Depends(require_login),
                                         db: Session = Depends(get_db), datum: str = Form(""),
                                         csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        try:
            d = dt.date.fromisoformat(datum)
            for per in forfallna_periodiseringar(db, user.organization_id, d):
                aterfor_periodisering_post(db, per, d)
        except (ValidationError, ValueError) as e:
            db.rollback()
            return render(request, "periodiseringar.html",
                          _per_ctx(request, data, user, db, None, form={},
                                   error=str(e) if isinstance(e, ValidationError) else "Ogiltigt datum"), 400)
        return RedirectResponse("/periodiseringar?msg=periodiseringar_aterforda", 303)

    # ---------- reskontra ----------
    RESKONTRA_VYER = {"oppna": "Öppna", "forfallna": "Förfallna", "betalda": "Betalda", "alla": "Alla"}

    def _resk_ctx(request, data, user, db, typ, visa, **kw):
        org = org_of(db, user)
        idag = dt.date.today()
        alla = [(f, faktura_status(f, idag)) for f in reskontra(db, org.id, typ)]
        filt = {"oppna": lambda st: st["kvar"] > 0, "forfallna": lambda st: st["status"] == "forfallen",
                "betalda": lambda st: st["status"] == "betald", "alla": lambda st: True}[visa]
        motparter = sorted({f.motpart.namn for f, _ in alla})
        return ctx(request, data, user=user, org=org, nav=f"reskontra_{typ}", typ=typ, r=RESKONTRA[typ],
                   visa=visa, vyer=RESKONTRA_VYER, lista=[(f, st) for f, st in alla if filt(st)],
                   antal={k: sum(1 for _, st in alla if f2(st)) for k, f2 in (
                       ("oppna", lambda st: st["kvar"] > 0), ("forfallna", lambda st: st["status"] == "forfallen"))},
                   summ=reskontra_sammanfattning(db, org.id, typ, idag), idag=idag,
                   konton=[k for k in konton_for(db, org.id)
                           if any(lo <= k.nummer <= hi for lo, hi in RESKONTRA[typ]["intervall"])],
                   motparter=motparter,
                   nasta_nr=nasta_kundfakturanummer(db, org.id) if typ == "kund" else "", **kw)

    @app.get("/reskontra/{typ}", response_class=HTMLResponse)
    def reskontra_sida(request: Request, typ: str, visa: str = "oppna", login=Depends(require_login),
                       db: Session = Depends(get_db)):
        user, data = login
        if typ not in RESKONTRA:
            return RedirectResponse("/reskontra/kund", 303)
        visa = visa if visa in RESKONTRA_VYER else "oppna"
        return render(request, "reskontra.html", _resk_ctx(request, data, user, db, typ, visa, form={}, error=None))

    @app.post("/reskontra/{typ}")
    async def reskontra_ny(request: Request, typ: str, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        if typ not in RESKONTRA:
            return RedirectResponse("/reskontra/kund", 303)
        f = {k: str(form.get(k, "")) for k in ("motpart", "fakturanummer", "fakturadatum", "forfallodatum",
                                                "konto", "netto", "moms", "text")}
        try:
            try:
                fd = dt.date.fromisoformat(f["fakturadatum"])
                ff = dt.date.fromisoformat(f["forfallodatum"])
            except ValueError as err:
                raise ValidationError("Ogiltigt datum") from err
            k = _parse_konto(f["konto"])
            registrera_faktura(db, user.organization_id, typ, f["motpart"], f["fakturanummer"], fd, ff,
                               int(k) if k.isdigit() else 0, till_ore(f["netto"], "Belopp"),
                               int(f["moms"]) if f["moms"].isdigit() else 0, f["text"])
        except ValidationError as e:
            db.rollback()
            return render(request, "reskontra.html",
                          _resk_ctx(request, data, user, db, typ, "oppna", form=f, error=str(e)), 400)
        return RedirectResponse(f"/reskontra/{typ}?msg=faktura_skapad", 303)

    @app.get("/reskontra/faktura/{fid:int}", response_class=HTMLResponse)
    def reskontra_faktura(request: Request, fid: int, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        f = db.get(models.ReskontraFaktura, fid)
        if f is None or f.organization_id != user.organization_id:
            return render(request, "error.html", ctx(request, data, user=user, org=org_of(db, user),
                                                     title="Fakturan finns inte", text=""), 404)
        return render(request, "reskontra_faktura.html",
                      ctx(request, data, user=user, org=org_of(db, user), nav=f"reskontra_{f.typ}", f=f,
                          r=RESKONTRA[f.typ], st=faktura_status(f), idag=dt.date.today(), error=None))

    @app.post("/reskontra/faktura/{fid:int}/betalning")
    async def reskontra_betalning(request: Request, fid: int, login=Depends(require_login),
                                  db: Session = Depends(get_db), datum: str = Form(""), belopp: str = Form(""),
                                  konto: str = Form("1930"), tillbaka: str = Form(""), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        f = db.get(models.ReskontraFaktura, fid)
        if f is None or f.organization_id != user.organization_id:
            return RedirectResponse("/reskontra/kund", 303)
        try:
            try:
                d = dt.date.fromisoformat(datum)
            except ValueError as err:
                raise ValidationError("Ogiltigt datum") from err
            registrera_betalning(db, f, d, till_ore(belopp, "Belopp"), int(konto) if konto.isdigit() else 0)
        except ValidationError as e:
            db.rollback()
            return render(request, "reskontra_faktura.html",
                          ctx(request, data, user=user, org=org_of(db, user), nav=f"reskontra_{f.typ}", f=f,
                              r=RESKONTRA[f.typ], st=faktura_status(f), idag=dt.date.today(), error=str(e)), 400)
        mal = f"/reskontra/{f.typ}" if tillbaka == "lista" else f"/reskontra/faktura/{f.id}"
        return RedirectResponse(f"{mal}?msg=betalning_skapad", 303)

    # ---------- anläggningstillgångar ----------
    def _tg_ctx(request, data, user, db, ar, **kw):
        org = org_of(db, user)
        lista = tillgangar(db, org.id)
        return ctx(request, data, user=user, org=org, nav="tillgangar", ar=ar, lista=lista,
                   kategorier=TILLGANG_KATEGORIER, forslag=avskrivningar_att_bokfora(db, org.id, ar),
                   alla_ar=sorted(set(_ar_med_data(db, org.id)) | {dt.date.today().year, dt.date.today().year - 1}
                                  | {t.anskaffad.year for t in lista}, reverse=True),
                   sparrade=set(sparrade_ar(db, org.id)), idag=dt.date.today(), **kw)

    @app.get("/tillgangar", response_class=HTMLResponse)
    def tillgangar_sida(request: Request, ar: int | None = None, login=Depends(require_login),
                        db: Session = Depends(get_db)):
        user, data = login
        ar = ar or dt.date.today().year - (1 if dt.date.today().month <= 6 else 0)
        return render(request, "tillgangar.html", _tg_ctx(request, data, user, db, ar, form={}, error=None))

    @app.post("/tillgangar")
    async def tillgang_skapa(request: Request, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        form = await request.form()
        if not csrf_ok(data, form.get("csrf_token")):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        f = {k: str(form.get(k, "")) for k in ("namn", "kategori", "anskaffad", "varde", "livslangd",
                                                "bokfor_inkop", "betalkonto", "moms")}
        try:
            try:
                anskaffad = dt.date.fromisoformat(f["anskaffad"])
            except ValueError as err:
                raise ValidationError("Ogiltigt anskaffningsdatum") from err
            if not f["livslangd"].isdigit():
                raise ValidationError("Ange livslängd i hela år")
            skapa_tillgang(db, user.organization_id, f["namn"], f["kategori"], anskaffad,
                           till_ore(f["varde"], "Anskaffningsvärde"), int(f["livslangd"]),
                           bokfor_inkop=bool(f["bokfor_inkop"]),
                           betalkonto=int(f["betalkonto"]) if f["betalkonto"].isdigit() else 1930,
                           moms_sats=int(f["moms"]) if f["moms"].isdigit() else 0)
        except ValidationError as e:
            db.rollback()
            return render(request, "tillgangar.html",
                          _tg_ctx(request, data, user, db, dt.date.today().year, form=f, error=str(e)), 400)
        return RedirectResponse("/tillgangar?msg=tillgang_skapad", 303)

    @app.get("/tillgangar/{tid:int}", response_class=HTMLResponse)
    def tillgang_detalj(request: Request, tid: int, login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        tg = db.get(models.Anlaggningstillgang, tid)
        if tg is None or tg.organization_id != user.organization_id:
            return render(request, "error.html", ctx(request, data, user=user, org=org_of(db, user),
                                                     title="Tillgången finns inte", text=""), 404)
        namn = {k.nummer: k.namn for k in konton_for(db, user.organization_id)}
        return render(request, "tillgang_detalj.html",
                      ctx(request, data, user=user, org=org_of(db, user), nav="tillgangar", tg=tg,
                          plan=avskrivningsplan(tg), kontonamn=namn))

    @app.post("/tillgangar/avskrivningar/{ar:int}")
    async def tillgang_avskriv(request: Request, ar: int, login=Depends(require_login),
                               db: Session = Depends(get_db), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        try:
            bokfor_arets_avskrivningar(db, user.organization_id, ar)
        except ValidationError as e:
            db.rollback()
            return render(request, "tillgangar.html", _tg_ctx(request, data, user, db, ar, form={}, error=str(e)), 400)
        return RedirectResponse(f"/tillgangar?ar={ar}&msg=avskrivningar_bokforda", 303)

    # ---------- momsredovisning ----------
    def _moms_ctx(request, data, user, db, ar, **kw):
        org = org_of(db, user)
        perioder = momsperioder_status(db, org.id, moms_perioder(ar, org.moms_period))
        return ctx(request, data, user=user, org=org, nav="moms", ar=ar, perioder=perioder,
                   alla_ar=sorted(set(_ar_med_data(db, org.id)) | {dt.date.today().year}, reverse=True),
                   saldo_2650=moms_redovisningskonto_saldo(db, org.id), idag=dt.date.today(),
                   sparrade=set(sparrade_ar(db, org.id)), **kw)

    @app.get("/moms", response_class=HTMLResponse)
    def moms_sida(request: Request, ar: int | None = None, login=Depends(require_login),
                  db: Session = Depends(get_db)):
        user, data = login
        return render(request, "moms.html", _moms_ctx(request, data, user, db, ar or dt.date.today().year, error=None))

    @app.post("/moms/{ar:int}/{key}/redovisa")
    async def moms_redovisa(request: Request, ar: int, key: str, login=Depends(require_login),
                            db: Session = Depends(get_db), csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        org = org_of(db, user)
        p = next((x for x in moms_perioder(ar, org.moms_period) if x["key"] == key), None)
        if p is None:
            return RedirectResponse(f"/moms?ar={ar}", 303)
        try:
            bokfor_momsredovisning(db, org.id, p["fran"], p["till"])
        except ValidationError as e:
            db.rollback()
            return render(request, "moms.html", _moms_ctx(request, data, user, db, ar, error=str(e)), 400)
        return RedirectResponse(f"/moms?ar={ar}&msg=moms_redovisad#{key}", 303)

    @app.post("/moms/betalning")
    async def moms_betalning(request: Request, login=Depends(require_login), db: Session = Depends(get_db),
                             datum: str = Form(""), konto: str = Form("1930"), ar: str = Form(""),
                             csrf_token: str = Form("")):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return PlainTextResponse("Ogiltig CSRF-token", 403)
        ar_i = int(ar) if ar.isdigit() else dt.date.today().year
        try:
            bokfor_momsbetalning(db, user.organization_id, dt.date.fromisoformat(datum),
                                 int(konto) if konto.isdigit() else 0)
        except (ValidationError, ValueError) as e:
            db.rollback()
            return render(request, "moms.html", _moms_ctx(request, data, user, db, ar_i,
                          error=str(e) if isinstance(e, ValidationError) else "Ogiltigt datum"), 400)
        return RedirectResponse(f"/moms?ar={ar_i}&msg=moms_betald", 303)

    # ---------- kontoplan ----------
    @app.get("/kontoplan", response_class=HTMLResponse)
    def kontoplan(request: Request, q: str = "", login=Depends(require_login), db: Session = Depends(get_db)):
        user, data = login
        org = org_of(db, user)
        konton = konton_for(db, org.id)
        return render(request, "kontoplan.html",
                      ctx(request, data, user=user, org=org, nav="kontoplan", konton=konton, q=q[:50]))

    @app.post("/kontoplan")
    async def nytt_konto(
        request: Request,
        login=Depends(require_login),
        db: Session = Depends(get_db),
        csrf_token: str = Form(""),
        nummer: str = Form(""),
        namn: str = Form(""),
    ):
        user, data = login
        if not csrf_ok(data, csrf_token):
            return RedirectResponse("/kontoplan?msg=csrf", 303)
        try:
            n = int(nummer)
            if not 1000 <= n <= 9999:
                raise ValueError
        except ValueError:
            return RedirectResponse("/kontoplan?msg=konto_nummer", 303)
        if not namn.strip():
            return RedirectResponse("/kontoplan?msg=konto_namn", 303)
        if db.get(models.Konto, n):
            return RedirectResponse("/kontoplan?msg=konto_finns", 303)
        # Kontonumret är primärnyckel och därmed globalt (se models.Konto).
        # Taket hindrar att ett konto lägger beslag på hundratals nummer som
        # andra organisationer då inte kan använda. Rätt lösning är en
        # sammansatt nyckel (organization_id, nummer) — kräver migrering.
        egna = db.scalar(select(func.count(models.Konto.nummer)).where(
            models.Konto.organization_id == user.organization_id)) or 0
        if egna >= MAX_EGNA_KONTON:
            return RedirectResponse("/kontoplan?msg=konto_for_manga", 303)
        db.add(models.Konto(nummer=n, namn=namn.strip()[:200], klass=n // 1000, grupp=n // 100,
                            organization_id=user.organization_id))
        logga(db, "konto_tillagt", user.organization_id, text=f"{n} {namn.strip()[:200]}")
        db.commit()
        return RedirectResponse(f"/kontoplan?msg=konto_skapat#k{n}", 303)

    # ---------- konto, säkerhet, medlemmar, ändringslogg ----------
    from types import SimpleNamespace

    from . import konto_rutter
    konto_rutter.installera(app, SimpleNamespace(
        get_db=get_db, require_login=require_login, render=render, ctx=ctx, session_of=session_of,
        settings=settings, sessionsrad=_sessionsrad, session_ok=session_ok, org_of=org_of,
        klient_ip=_klient_ip, ny_session=ny_session, satt_sessionskaka=satt_sessionskaka,
        meddelanden=MEDDELANDEN))

    # ---------- 500 ----------
    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc):
        """Oväntat fel: visa vår egen sida, med säkerhetsrubriker.

        Utan hanteraren returnerar Starlette "Internal Server Error" i klartext,
        helt utan CSP och X-Frame-Options (felhanteraren ligger utanför vår
        middleware). Felet loggas av uvicorn som vanligt."""
        resp = render(request, "error.html",
                      {"session_data": {}, "flash": None, "nav": "",
                       "title": "Något gick fel",
                       "text": "Felet är loggat. Försök igen, eller hör av dig om det återkommer."}, 500)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "private, no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        return resp

    # ---------- 404 ----------
    @app.exception_handler(404)
    async def not_found(request: Request, exc):
        return render(request, "error.html", {"session_data": {}, "flash": None, "nav": "",
                                              "title": "Sidan finns inte",
                                              "text": "Länken kan vara fel eller sidan flyttad."}, 404)

    return app


app = create_app()
