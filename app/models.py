"""Domain models: Organization, User, Konto, Verifikation, VerifikationsRad.

Amounts are stored as integer öre (1 SEK = 100 öre) to avoid float issues.

Verifikationer are IMMUTABLE: there is no update path. Errors are corrected by
annulment — a counter-verifikation (motverifikat) with mirrored debet/kredit
and an `annulled_by_id` link back to the annulled verifikation.
"""
from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    orgnr: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)
    moms_period: Mapped[str] = mapped_column(
        String(10), default="kvartal"
    )  # "manads" | "kvartal"
    foretagsform: Mapped[str | None] = mapped_column(String(10), nullable=True)  # "ab" | "ef" | "hb"

    users: Mapped[list[User]] = relationship(back_populates="organization")
    verifikationer: Mapped[list[Verifikation]] = relationship(back_populates="organization")


class User(Base):
    """En inloggningsbar person.

    `organization_id` är det företag användaren just nu arbetar i (aktivt
    företag). Behörigheten avgörs ALDRIG av den kolumnen utan av `Medlemskap`:
    require_login kontrollerar vid varje anrop att användaren fortfarande är
    medlem i det aktiva företaget, så att en borttagen medlem inte behåller
    åtkomst via en gammal kolumnvärde."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False
    )
    namn: Mapped[str | None] = mapped_column(String(200), nullable=True)
    skapad_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=True)
    email_verifierad_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    losenord_andrat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    senast_inloggad_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # TOTP-hemligheten lagras krypterad (app/tvafaktor.py). Satt men utan
    # aktiverad_at = påbörjad aktivering som inte bekräftats med en kod än.
    totp_hemlighet: Mapped[str | None] = mapped_column(String(300), nullable=True)
    totp_aktiverad_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # senast använda 30-sekundersteg: samma kod får inte användas två gånger
    totp_senaste_steg: Mapped[int | None] = mapped_column(Integer, nullable=True)

    organization: Mapped[Organization] = relationship(back_populates="users")

    @property
    def har_tvafaktor(self) -> bool:
        return self.totp_aktiverad_at is not None

    @property
    def email_verifierad(self) -> bool:
        return self.email_verifierad_at is not None


class LoginSession(Base):
    """Server-side session registry: logout deletes the row, which invalidates the cookie."""

    __tablename__ = "login_sessions"

    sid: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(), default=lambda: datetime.now(UTC)
    )
    # 0 = lösenordet är rätt men tvåfaktorskoden återstår. Sessionen ger då
    # bara åtkomst till /login/2fa. NULL (äldre rader) räknas som klar.
    mfa_ok: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    mfa_forsok: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(200), nullable=True)
    senast_sedd: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class Konto(Base):
    __tablename__ = "konton"
    __table_args__ = (CheckConstraint("klass BETWEEN 1 AND 9", name="ck_konto_klass"),)

    nummer: Mapped[int] = mapped_column(Integer, primary_key=True)
    namn: Mapped[str] = mapped_column(String(200))
    klass: Mapped[int] = mapped_column(Integer)  # 1-9, equals first digit of nummer
    grupp: Mapped[int] = mapped_column(Integer)  # first two digits
    moms_sats: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 25/12/6/0 default where applicable
    # NULL = delad BAS-kontoplan (seed). Satt = eget konto som bara den organisationen ser.
    # Begränsning: nummer är fortfarande PK, så två organisationer kan inte ha
    # samma egna kontonummer (kräver sammansatt nyckel + migrering — senare med Alembic).
    organization_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id"), nullable=True, index=True
    )


class Verifikation(Base):
    __tablename__ = "verifikationer"
    __table_args__ = (
        UniqueConstraint("organization_id", "year", "nummer", name="uq_verifikat_lopnummer"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    nummer: Mapped[int] = mapped_column(Integer, nullable=False)  # löpnummer per year
    datum: Mapped[date] = mapped_column(Date, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    annulled_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("verifikationer.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # vem som bokförde (behandlingshistorik). NULL för äldre verifikationer.
    skapad_av_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    organization: Mapped[Organization] = relationship(back_populates="verifikationer")
    rader: Mapped[list[VerifikationsRad]] = relationship(
        back_populates="verifikation", cascade="all, delete-orphan"
    )


class VerifikationsRad(Base):
    __tablename__ = "verifikationsrader"

    id: Mapped[int] = mapped_column(primary_key=True)
    verifikation_id: Mapped[int] = mapped_column(
        ForeignKey("verifikationer.id"), nullable=False, index=True
    )
    konto_nummer: Mapped[int] = mapped_column(
        ForeignKey("konton.nummer"), nullable=False
    )
    debet_ore: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kredit_ore: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    moms_sats: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 25/12/6/0, valfritt per rad

    verifikation: Mapped[Verifikation] = relationship(back_populates="rader")
    konto: Mapped[Konto] = relationship()


class Anlaggningstillgang(Base):
    """Anläggningstillgång med linjär avskrivningsplan (kap 3/7 i boken)."""

    __tablename__ = "anlaggningstillgangar"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    namn: Mapped[str] = mapped_column(String(200), nullable=False)
    konto_nummer: Mapped[int] = mapped_column(
        ForeignKey("konton.nummer"), nullable=False
    )  # t.ex. 1210 Inventarier, 1220 Maskiner
    ack_konto_nummer: Mapped[int] = mapped_column(
        ForeignKey("konton.nummer"), nullable=False
    )  # t.ex. 1219/1229 Ackumulerade avskrivningar
    avskrivningskonto_nummer: Mapped[int] = mapped_column(
        ForeignKey("konton.nummer"), nullable=False
    )  # t.ex. 7820
    anskaffad: Mapped[date] = mapped_column(Date, nullable=False)
    anskaffningsvarde_ore: Mapped[int] = mapped_column(Integer, nullable=False)
    livstid_manader: Mapped[int] = mapped_column(Integer, nullable=False)  # 60 = 5 år
    avskrivet_ore: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avskrivet_tom_ar: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 1 = första året räknas från anskaffningsmånaden (UI:t, vanlig praxis);
    # NULL = lärobokens metod (helt år även för nyförvärv)
    proportionell: Mapped[int | None] = mapped_column(Integer, nullable=True)

    organization: Mapped[Organization] = relationship()


class SparratAr(Base):
    """Spärrat räkenskapsår — inga nya eller ändrade verifikationer får
    dateras till året efter bokslut/spärrning.

    Juridisk grund: god redovisningssed/BFN-praxis, inte BFL-lydelse —
    jfr BFL 5 kap 9-10 §§ (rättelse kräver angivande av när/vem) och
    7 kap 2 § (bevarandetid). Se docs/legal/lagsubstrat.md."""

    __tablename__ = "sparrade_ar"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    ar: Mapped[int] = mapped_column(Integer, nullable=False)
    sparrat_at: Mapped[date] = mapped_column(Date, nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "ar", name="uq_sparr_org_ar"),
    )


class BankRad(Base):
    """Obokförda banktransaktioner (staging innan kontering).

    Radhash deduperar om-uppladdningar av överlappande exportfiler
    (samma nyckel som bank-parse: konto, datum, text, belopp, saldo).
    verifikation_id sätts när raden konterats (smart kontering / manuell).
    """

    __tablename__ = "bankrader"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(30))          # handelsbanken | ica
    kontonamn: Mapped[str] = mapped_column(String(100), default="")
    trans_datum: Mapped[date] = mapped_column(Date, nullable=False)
    text: Mapped[str] = mapped_column(Text, default="")
    amount_ore: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_ore: Mapped[int | None] = mapped_column(Integer, nullable=True)
    radhash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    skapad_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    verifikation_id: Mapped[int | None] = mapped_column(
        ForeignKey("verifikationer.id"), nullable=True, index=True
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "radhash", name="uq_bankrad_hash"),
    )


class Periodisering(Base):
    """Periodisering (förutbetald/upplupen kostnad eller intäkt) med valfri återföring.

    Själva bokföringen ligger i vanliga verifikationer; den här tabellen håller
    ihop originalet och återföringen så att UI:t kan visa status och erbjuda
    "Återför". Status härleds från verifikationerna (annullering respekteras)."""

    __tablename__ = "periodiseringar"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    typ: Mapped[str] = mapped_column(String(30), nullable=False)
    datum: Mapped[date] = mapped_column(Date, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    belopp_ore: Mapped[int] = mapped_column(Integer, nullable=False)
    resultat_konto: Mapped[int] = mapped_column(Integer, nullable=False)
    balans_konto: Mapped[int] = mapped_column(Integer, nullable=False)
    verifikation_id: Mapped[int] = mapped_column(ForeignKey("verifikationer.id"), nullable=False)
    aterforing_id: Mapped[int | None] = mapped_column(ForeignKey("verifikationer.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    verifikation: Mapped[Verifikation] = relationship(foreign_keys=[verifikation_id])
    aterforing: Mapped[Verifikation | None] = relationship(foreign_keys=[aterforing_id])


class MomsRedovisning(Base):
    """Bokförd momsredovisning för en period: momskontona förs över till 2650.

    Verifikationen räknas inte med i momsrapporten (den nollställer bara
    kontona); flera redovisningar per period är möjliga om något bokförts i
    efterhand (då redovisas mellanskillnaden)."""

    __tablename__ = "momsredovisningar"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    fran: Mapped[date] = mapped_column(Date, nullable=False)
    till: Mapped[date] = mapped_column(Date, nullable=False)
    verifikation_id: Mapped[int] = mapped_column(ForeignKey("verifikationer.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    verifikation: Mapped[Verifikation] = relationship()


class Motpart(Base):
    """Kund eller leverantör i reskontran."""

    __tablename__ = "motparter"
    __table_args__ = (UniqueConstraint("organization_id", "typ", "namn", name="uq_motpart_namn"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    typ: Mapped[str] = mapped_column(String(12), nullable=False)  # "kund" | "leverantor"
    namn: Mapped[str] = mapped_column(String(200), nullable=False)
    orgnr: Mapped[str | None] = mapped_column(String(20), nullable=True)


class ReskontraFaktura(Base):
    """Faktura i kund- eller leverantörsreskontran. Bokföringen ligger i
    verifikation_id; betalningar i ReskontraBetalning. Status härleds."""

    __tablename__ = "reskontrafakturor"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    typ: Mapped[str] = mapped_column(String(12), nullable=False)  # "kund" | "leverantor"
    motpart_id: Mapped[int] = mapped_column(ForeignKey("motparter.id"), nullable=False)
    fakturanummer: Mapped[str] = mapped_column(String(50), nullable=False)
    fakturadatum: Mapped[date] = mapped_column(Date, nullable=False)
    forfallodatum: Mapped[date] = mapped_column(Date, nullable=False)
    text: Mapped[str] = mapped_column(Text, default="")
    konto: Mapped[int] = mapped_column(Integer, nullable=False)       # intäkts-/kostnadskonto
    moms_sats: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    netto_ore: Mapped[int] = mapped_column(Integer, nullable=False)
    moms_ore: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_ore: Mapped[int] = mapped_column(Integer, nullable=False)
    verifikation_id: Mapped[int] = mapped_column(ForeignKey("verifikationer.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    motpart: Mapped[Motpart] = relationship()
    verifikation: Mapped[Verifikation] = relationship()
    betalningar: Mapped[list[ReskontraBetalning]] = relationship(back_populates="faktura",
                                                                  order_by="ReskontraBetalning.datum")


class ReskontraBetalning(Base):
    __tablename__ = "reskontrabetalningar"

    id: Mapped[int] = mapped_column(primary_key=True)
    faktura_id: Mapped[int] = mapped_column(ForeignKey("reskontrafakturor.id"), nullable=False, index=True)
    datum: Mapped[date] = mapped_column(Date, nullable=False)
    belopp_ore: Mapped[int] = mapped_column(Integer, nullable=False)
    verifikation_id: Mapped[int] = mapped_column(ForeignKey("verifikationer.id"), nullable=False)

    faktura: Mapped[ReskontraFaktura] = relationship(back_populates="betalningar")
    verifikation: Mapped[Verifikation] = relationship()


class Underlag(Base):
    """Verifikationsunderlag: kvitto eller faktura kopplad till en verifikation.

    Filen ligger på disk utanför webbroten under ett slumpat namn
    (`lagringsnamn`); `filnamn` är bara det sanerade namn användaren laddade
    upp och används aldrig som sökväg. `sha256` gör det möjligt att visa att
    filen inte ändrats sedan den togs emot (BFL 5 kap.)."""

    __tablename__ = "underlag"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id"), nullable=False, index=True
    )
    verifikation_id: Mapped[int] = mapped_column(
        ForeignKey("verifikationer.id"), nullable=False, index=True
    )
    filnamn: Mapped[str] = mapped_column(String(200), nullable=False)
    lagringsnamn: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    media_typ: Mapped[str] = mapped_column(String(100), nullable=False)
    storlek: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    uppladdad_av_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    uppladdad_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    verifikation: Mapped[Verifikation] = relationship()


# ---------------------------------------------------------------------------
# Konto och säkerhet: medlemskap, inbjudningar, engångstoken, 2FA, ändringslogg
# ---------------------------------------------------------------------------

ROLLER = {
    "agare": "Ägare",          # allt, inklusive medlemmar, inställningar och att öppna låsta år
    "bokforare": "Bokförare",  # all bokföring och periodslut, men inte medlemmar eller inställningar
    "las": "Läsbehörig",       # läser allt, ändrar inget (t.ex. revisor)
}


class Medlemskap(Base):
    """Vilka företag en användare har åtkomst till, och med vilken roll.

    En användare kan vara medlem i flera företag (förberett för byråer)."""

    __tablename__ = "medlemskap"
    __table_args__ = (
        UniqueConstraint("user_id", "organization_id", name="uq_medlemskap"),
        CheckConstraint("roll IN ('agare', 'bokforare', 'las')", name="ck_medlemskap_roll"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    roll: Mapped[str] = mapped_column(String(20), nullable=False)
    skapad_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    inbjuden_av_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    user: Mapped[User] = relationship(foreign_keys=[user_id])
    organization: Mapped[Organization] = relationship()


class Inbjudan(Base):
    """Inbjudan till ett företag. Bara sha256 av länkens token lagras."""

    __tablename__ = "inbjudningar"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    roll: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    skapad_av_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    skapad_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    giltig_till: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepterad_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    aterkallad_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    organization: Mapped[Organization] = relationship()
    skapad_av: Mapped[User] = relationship()


class EngangsToken(Base):
    """Länkar för e-postverifiering och lösenordsåterställning.

    Bara sha256 av token lagras: den som läser databasen kan inte använda en
    länk. Varje token gäller en gång och har ett utgångsdatum."""

    __tablename__ = "engangstoken"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    syfte: Mapped[str] = mapped_column(String(20), nullable=False)   # "verifiera" | "aterstall"
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    skapad_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    giltig_till: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    anvand_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Aterstallningskod(Base):
    """Engångskoder som ersätter autentiseringsappen om telefonen försvinner."""

    __tablename__ = "aterstallningskoder"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    kod_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    anvand_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Handelse(Base):
    """Ändringslogg (behandlingshistorik). Skrivs bara, ändras aldrig.

    Varje rad bär sha256 av föregående rads hash plus sitt eget innehåll, per
    företag. Ändras eller raderas en rad i efterhand bryts kedjan, och
    logg.verifiera_kedja() pekar ut var."""

    __tablename__ = "handelser"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), nullable=True, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    tid: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    typ: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    objekt_typ: Mapped[str | None] = mapped_column(String(40), nullable=True)
    objekt_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    foregaende_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)

    user: Mapped[User | None] = relationship()


class NyckeltalRequest(Base):
    """Beställning av gratisprovet /nyckeltal: e-post + orgnr, kortlivad.

    Innehåller personuppgift (e-post) och raderas därför efter 30 dagar av
    nyckeltal.rensa_gamla — se integritetspolicyn. `status` går
    pending -> running -> done | error (körtillståndet styrs av
    scripts/nyckeltal_worker.py)."""

    __tablename__ = "nyckeltal_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), index=True)
    orgnr_json: Mapped[str] = mapped_column(Text)  # kommaseparerade, Luhn-validerade
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    sent: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    felmeddelande: Mapped[str | None] = mapped_column(Text, nullable=True)
