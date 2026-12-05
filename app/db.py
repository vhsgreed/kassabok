"""SQLAlchemy engine/session setup (SQLite, WAL)."""
from __future__ import annotations

import re

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str | None = None):
    url = database_url or get_settings().database_url
    kwargs: dict = {"echo": False}
    if url in ("sqlite://", "sqlite:///:memory:"):
        # Minnesdatabas: alla anslutningar måste dela samma DB (annars ser seed/test olika DB:er)
        from sqlalchemy.pool import StaticPool
        kwargs["connect_args"] = {"check_same_thread": False}
        kwargs["poolclass"] = StaticPool
    elif url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return engine


def make_session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine):
    """Simple init script (schema create). Alembic planned for week 2+."""
    from . import models  # noqa: F401
    Base.metadata.create_all(engine)
    _migrate_orgnr_nullable(engine)
    _migrate_konto_organization(engine)
    _migrate_add_column(engine, "organizations", "foretagsform", "VARCHAR(10)")
    _migrate_add_column(engine, "anlaggningstillgangar", "proportionell", "INTEGER")
    # konto och säkerhet (2026-09-23)
    for kolumn, typ in [("namn", "VARCHAR(200)"), ("skapad_at", "DATETIME"),
                        ("email_verifierad_at", "DATETIME"), ("losenord_andrat_at", "DATETIME"),
                        ("senast_inloggad_at", "DATETIME"), ("totp_hemlighet", "VARCHAR(300)"),
                        ("totp_aktiverad_at", "DATETIME"), ("totp_senaste_steg", "INTEGER")]:
        _migrate_add_column(engine, "users", kolumn, typ)
    for kolumn, typ in [("mfa_ok", "INTEGER"), ("mfa_forsok", "INTEGER"), ("ip", "VARCHAR(64)"),
                        ("user_agent", "VARCHAR(200)"), ("senast_sedd", "DATETIME")]:
        _migrate_add_column(engine, "login_sessions", kolumn, typ)
    _migrate_add_column(engine, "verifikationer", "skapad_av_id", "INTEGER")
    _migrate_medlemskap(engine)


def _migrate_medlemskap(engine):
    """Före medlemskapen hörde varje användare till exakt ett företag via
    users.organization_id. Varje sådan användare blir ägare i sitt företag, så
    att ingen tappar åtkomst när behörigheten flyttas till medlemskap."""
    from sqlalchemy import text
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO medlemskap (user_id, organization_id, roll, skapad_at) "
            "SELECT u.id, u.organization_id, 'agare', CURRENT_TIMESTAMP FROM users u "
            "WHERE NOT EXISTS (SELECT 1 FROM medlemskap m "
            "                  WHERE m.user_id = u.id AND m.organization_id = u.organization_id)"))


def _migrate_add_column(engine, tabell: str, kolumn: str, typ: str):
    """Lägg till en nullbar kolumn i en äldre DB (create_all rör aldrig befintliga tabeller)."""
    from sqlalchemy import inspect, text
    # identifierare kan inte bindas som parametrar; de kommer bara från kod,
    # men vi kontrollerar dem ändå så att ingen råkar skicka in dem utifrån
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", x) for x in (tabell, kolumn)):
        raise ValueError("Otillåtet tabell- eller kolumnnamn")
    if not re.fullmatch(r"[A-Z]+(\(\d+\))?", typ):
        raise ValueError("Otillåten kolumntyp")
    if kolumn in {c["name"] for c in inspect(engine).get_columns(tabell)}:
        return
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {tabell} ADD COLUMN {kolumn} {typ}"))


def _migrate_konto_organization(engine):
    """konton.organization_id (egna konton per organisation). Äldre DB:er saknar
    kolumnen: lägg till den, och tilldela befintliga icke-seed-konton till den
    organisation som ensam har bokfört på dem (övriga förblir delade)."""
    import json
    from pathlib import Path

    from sqlalchemy import inspect, text
    cols = {c["name"] for c in inspect(engine).get_columns("konton")}
    if "organization_id" in cols:
        return
    seed = {r["nummer"] for r in json.loads(
        (Path(__file__).parent.parent / "seed" / "kontoplan.json").read_text(encoding="utf-8"))}
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE konton ADD COLUMN organization_id INTEGER REFERENCES organizations(id)"))
        egna = [n for (n,) in conn.execute(text("SELECT nummer FROM konton")).all() if n not in seed]
        for n in egna:
            orgs = conn.execute(text(
                "SELECT DISTINCT v.organization_id FROM verifikationsrader r "
                "JOIN verifikationer v ON v.id = r.verifikation_id WHERE r.konto_nummer = :n"), {"n": n}).all()
            if len(orgs) == 1:
                conn.execute(text("UPDATE konton SET organization_id = :o WHERE nummer = :n"),
                             {"o": orgs[0][0], "n": n})


def synliga_konton(org_id: int):
    """WHERE-villkor: delade BAS-konton + organisationens egna."""
    from sqlalchemy import or_

    from . import models
    return or_(models.Konto.organization_id.is_(None), models.Konto.organization_id == org_id)


def _migrate_orgnr_nullable(engine):
    """create_all rör aldrig existerande tabeller: äldre DB:er har organizations.orgnr
    som NOT NULL (pentest H1). Rebuild-tabell-standard för SQLite om constraint kvarstår."""
    from sqlalchemy import text
    with engine.connect() as conn:
        cols = conn.execute(text("PRAGMA table_info(organizations)")).fetchall()
        orgnr = next((c for c in cols if c[1] == "orgnr"), None)
        if orgnr is None or not orgnr[3]:  # saknas eller redan nullable
            return
        # Copy-new / drop-old / rename-in-place: FK-referenser (users.organization_id)
        # pekar på namnet "organizations" och ska fortsätta göra det — därför
        # aldrig RENAME på originaltabellen.
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("""
            CREATE TABLE organizations_new (
                id INTEGER PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                orgnr VARCHAR(20),
                moms_period VARCHAR(10) NOT NULL DEFAULT 'kvartal'
            )"""))
        conn.execute(text(
            "INSERT INTO organizations_new (id, name, orgnr, moms_period) "
            "SELECT id, name, CASE WHEN orgnr = '' THEN NULL ELSE orgnr END, moms_period "
            "FROM organizations"))
        conn.execute(text("DROP TABLE organizations"))
        conn.execute(text("ALTER TABLE organizations_new RENAME TO organizations"))
        conn.commit()


def sync_kontoplan(engine):
    """Synka den delade kontoplanen mot seed/kontoplan.json (idempotent).

    Tre steg:
    1. nya seed-konton läggs till,
    2. namn och momssats uppdateras (seed är källan; delade konton redigeras
       inte via UI),
    3. delade konton som inte längre finns i seed tas bort **om de är oanvända**.

    Steg 3 behövs när ett konto var felaktigt (t.ex. 1750 hette "Momsfordran"
    men är "Upplupna hyresintäkter" i BAS). Konton med bokförda rader, och
    organisationernas egna konton (organization_id satt), lämnas alltid kvar —
    bokföringen ska aldrig ändras i efterhand.
    """
    import json
    from pathlib import Path

    from . import models
    seed_path = Path(__file__).parent.parent / "seed" / "kontoplan.json"
    rows = json.loads(seed_path.read_text(encoding="utf-8"))
    db = make_session_factory(engine)()
    try:
        befintliga = {k.nummer: k for k in db.query(models.Konto).all()}
        seed_nummer = set()
        for row in rows:
            n = row["nummer"]
            seed_nummer.add(n)
            if n in befintliga:
                k = befintliga[n]
                if k.organization_id is not None:
                    continue          # organisationens eget konto: seed äger det inte
                if k.namn != row["namn"]:
                    k.namn = row["namn"]
                if k.moms_sats != row.get("moms_sats"):
                    k.moms_sats = row.get("moms_sats")
            else:
                db.add(models.Konto(nummer=n, namn=row["namn"], klass=n // 1000,
                                    grupp=n // 100, moms_sats=row.get("moms_sats")))
        db.commit()
        # steg 3: rensa bort föråldrade delade konton som ingen bokfört på
        anvanda = {n for (n,) in db.query(models.VerifikationsRad.konto_nummer).distinct()}
        for n, k in befintliga.items():
            if n not in seed_nummer and k.organization_id is None and n not in anvanda:
                db.delete(k)
        db.commit()
    finally:
        db.close()
