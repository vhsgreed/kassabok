"""Konto och säkerhet: lösenord, e-postverifiering, tvåfaktor, sessioner och
medlemskap med roller.

Tjänstefunktionerna här är rena (tar db och objekt, kastar ValidationError) och
testas direkt. Rutterna ligger i app/konto_rutter.py.

Genomgående principer:
* **Inga svar som avslöjar om ett konto finns.** Glömt lösenord svarar likadant
  för okända adresser.
* **Engångslänkar lagras bara som sha256**, gäller en gång och har en utgångstid.
* **Allt som rör säkerheten loggas** i ändringsloggen och, där det är rimligt,
  meddelas användaren via e-post (lösenord bytt, tvåfaktor av/på).
* **Ett byte av lösenord loggar ut alla andra sessioner**, så att den som
  eventuellt kommit över det gamla lösenordet förlorar åtkomsten direkt.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import mail, models, tvafaktor
from .logg import logga
from .security import hash_password, verify_password
from .services import ValidationError

LOSENORD_MIN = 8
VERIFIERING_GILTIG = dt.timedelta(hours=48)
ATERSTALLNING_GILTIG = dt.timedelta(hours=1)
INBJUDAN_GILTIG = dt.timedelta(days=7)
MAX_MAIL_PER_TIMME = 3          # verifierings- och återställningsbrev per konto
MAX_INBJUDNINGAR_PER_DYGN = 20  # per företag
MAX_TVAFAKTOR_FORSOK = 5        # per inloggning, sedan måste lösenordet anges igen

# De vanligaste lösenorden i svenska läckor. Inte komplett — bara det mest uppenbara.
VANLIGA_LOSENORD = {
    "12345678", "123456789", "1234567890", "password", "password1", "lösenord", "losenord",
    "qwertyui", "qwerty123", "abcdefgh", "11111111", "00000000", "iloveyou", "sommar2026",
    "sommar2025", "vinter2026", "hemligt1", "saldoboken", "bokföring", "bokforing",
}


def nu() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(tzinfo=None)


def _naiv(t: dt.datetime | None) -> dt.datetime | None:
    """SQLite ger tillbaka tider utan tidszon; jämför alltid naivt i UTC."""
    if t is None:
        return None
    return t.astimezone(dt.UTC).replace(tzinfo=None) if t.tzinfo else t


def normalisera_epost(email: str) -> str:
    return (email or "").strip().lower()[:255]


def giltig_epost(email: str) -> bool:
    return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]{2,}", email or ""))


def kontrollera_nytt_losenord(losenord: str, email: str = "") -> None:
    if len(losenord or "") < LOSENORD_MIN:
        raise ValidationError(f"Lösenordet måste vara minst {LOSENORD_MIN} tecken")
    if len(losenord) > 500:
        raise ValidationError("Lösenordet är för långt")
    if losenord.lower() in VANLIGA_LOSENORD:
        raise ValidationError("Lösenordet är för vanligt. Välj något som är svårare att gissa.")
    if email and losenord.lower() == email.lower():
        raise ValidationError("Lösenordet får inte vara samma som e-postadressen")


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------- engångslänkar ----------
def skapa_engangstoken(db: Session, user: models.User, syfte: str, giltighet: dt.timedelta) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(models.EngangsToken(user_id=user.id, syfte=syfte, token_hash=_sha(raw),
                               skapad_at=nu(), giltig_till=nu() + giltighet))
    return raw


def anvand_engangstoken(db: Session, raw: str, syfte: str, forbruka: bool = True) -> models.User | None:
    """Användaren som länken gäller, eller None om den är okänd, använd eller
    utgången. forbruka=False kontrollerar utan att förbruka (visa formulär)."""
    if not raw or len(raw) > 100:
        return None
    t = db.scalar(select(models.EngangsToken).where(models.EngangsToken.token_hash == _sha(raw),
                                                    models.EngangsToken.syfte == syfte))
    if t is None or t.anvand_at is not None or _naiv(t.giltig_till) < nu():
        return None
    if forbruka:
        t.anvand_at = nu()
    return db.get(models.User, t.user_id)


def _mail_nyligen(db: Session, user: models.User, syfte: str) -> int:
    return db.scalar(select(func.count(models.EngangsToken.id)).where(
        models.EngangsToken.user_id == user.id, models.EngangsToken.syfte == syfte,
        models.EngangsToken.skapad_at > nu() - dt.timedelta(hours=1))) or 0


# ---------- e-postverifiering ----------
def skicka_verifiering(db: Session, user: models.User) -> bool:
    """Skickar en verifieringslänk. False om taket för utskick är nått."""
    if user.email_verifierad:
        return False
    if _mail_nyligen(db, user, "verifiera") >= MAX_MAIL_PER_TIMME:
        return False
    raw = skapa_engangstoken(db, user, "verifiera", VERIFIERING_GILTIG)
    db.commit()
    mail.skicka(user.email, "Bekräfta din e-postadress",
                "Hej!\n\nBekräfta att det här är din e-postadress genom att öppna länken:\n\n"
                f"{mail.lank('/verifiera/' + raw)}\n\n"
                "Länken gäller i 48 timmar.")
    return True


def verifiera_epost(db: Session, raw: str) -> models.User | None:
    user = anvand_engangstoken(db, raw, "verifiera")
    if user is None:
        return None
    if not user.email_verifierad:
        user.email_verifierad_at = nu()
        logga(db, "email_verifierad", user.organization_id, user_id=user.id, text=user.email)
    db.commit()
    return user


# ---------- lösenord ----------
def avsluta_sessioner(db: Session, user: models.User, utom_sid: str | None = None) -> int:
    q = db.query(models.LoginSession).filter(models.LoginSession.user_id == user.id)
    if utom_sid:
        q = q.filter(models.LoginSession.sid != utom_sid)
    return q.delete(synchronize_session=False)


def byt_losenord(db: Session, user: models.User, nuvarande: str, nytt: str, behall_sid: str | None) -> int:
    """Byter lösenord och loggar ut alla andra sessioner. Returnerar antalet."""
    if not verify_password(nuvarande or "", user.password_hash):
        raise ValidationError("Nuvarande lösenord stämmer inte")
    kontrollera_nytt_losenord(nytt, user.email)
    if verify_password(nytt, user.password_hash):
        raise ValidationError("Det nya lösenordet är samma som det gamla")
    user.password_hash = hash_password(nytt)
    user.losenord_andrat_at = nu()
    antal = avsluta_sessioner(db, user, utom_sid=behall_sid)
    logga(db, "losenord_andrat", user.organization_id, user_id=user.id,
          text=f"{antal} andra sessioner utloggade" if antal else "")
    db.commit()
    mail.skicka(user.email, "Ditt lösenord har ändrats",
                "Lösenordet till ditt Saldoboken-konto ändrades just.\n\n"
                "Var det inte du? Återställ lösenordet direkt:\n"
                f"{mail.lank('/glomt-losenord')}\n\n"
                "Alla andra inloggningar har loggats ut.")
    return antal


def begar_aterstallning(db: Session, email: str, ip: str | None = None) -> None:
    """Skickar en återställningslänk om kontot finns. Svarar alltid likadant."""
    user = db.scalar(select(models.User).where(models.User.email == normalisera_epost(email)))
    if user is None:
        return
    if _mail_nyligen(db, user, "aterstall") >= MAX_MAIL_PER_TIMME:
        return
    raw = skapa_engangstoken(db, user, "aterstall", ATERSTALLNING_GILTIG)
    logga(db, "aterstallning_begard", user.organization_id, user_id=user.id, ip=ip)
    db.commit()
    mail.skicka(user.email, "Återställ ditt lösenord",
                "Någon (förhoppningsvis du) har bett om att återställa lösenordet till ditt "
                "Saldoboken-konto.\n\nÖppna länken för att välja ett nytt lösenord:\n\n"
                f"{mail.lank('/aterstall/' + raw)}\n\n"
                "Länken gäller i en timme och kan bara användas en gång. Har du inte bett om "
                "detta behöver du inte göra något — ditt lösenord är oförändrat.")


def aterstall_losenord(db: Session, raw: str, nytt: str) -> models.User:
    user = anvand_engangstoken(db, raw, "aterstall", forbruka=False)
    if user is None:
        raise ValidationError("Länken är ogiltig eller har gått ut. Begär en ny.")
    kontrollera_nytt_losenord(nytt, user.email)
    anvand_engangstoken(db, raw, "aterstall")      # förbruka nu när lösenordet godkänts
    user.password_hash = hash_password(nytt)
    user.losenord_andrat_at = nu()
    # den som kan läsa inkorgen har bevisat att adressen är hens
    if not user.email_verifierad:
        user.email_verifierad_at = nu()
    antal = avsluta_sessioner(db, user)
    logga(db, "losenord_aterstallt", user.organization_id, user_id=user.id,
          text=f"{antal} sessioner utloggade" if antal else "")
    db.commit()
    mail.skicka(user.email, "Ditt lösenord har återställts",
                "Lösenordet till ditt Saldoboken-konto har återställts och alla inloggningar "
                "har loggats ut.\n\nVar det inte du? Kontakta oss omedelbart.")
    return user


# ---------- tvåfaktor ----------
def paborja_tvafaktor(db: Session, user: models.User) -> str:
    """Skapar en ny hemlighet (inte aktiv förrän den bekräftats med en kod)."""
    if user.har_tvafaktor:
        raise ValidationError("Tvåfaktor är redan aktiverad")
    hemlighet = tvafaktor.ny_hemlighet()
    user.totp_hemlighet = tvafaktor.kryptera(hemlighet)
    user.totp_senaste_steg = None
    db.commit()
    return hemlighet


def pagaende_hemlighet(user: models.User) -> str | None:
    return None if user.har_tvafaktor else tvafaktor.dekryptera(user.totp_hemlighet)


def _nya_koder(db: Session, user: models.User) -> list[str]:
    db.query(models.Aterstallningskod).filter(models.Aterstallningskod.user_id == user.id).delete()
    koder = tvafaktor.nya_aterstallningskoder()
    for k in koder:
        db.add(models.Aterstallningskod(user_id=user.id, kod_hash=tvafaktor.kod_hash(k)))
    return koder


def aktivera_tvafaktor(db: Session, user: models.User, kod: str) -> list[str]:
    """Bekräftar hemligheten med en kod. Returnerar återställningskoderna (visas en gång)."""
    hemlighet = pagaende_hemlighet(user)
    if hemlighet is None:
        raise ValidationError("Börja om aktiveringen")
    steg = tvafaktor.kontrollera(hemlighet, kod, None)
    if steg is None:
        raise ValidationError("Koden stämmer inte. Kontrollera att klockan i telefonen går rätt.")
    user.totp_aktiverad_at = nu()
    user.totp_senaste_steg = steg
    koder = _nya_koder(db, user)
    logga(db, "tvafaktor_aktiverad", user.organization_id, user_id=user.id)
    db.commit()
    mail.skicka(user.email, "Tvåfaktorsinloggning aktiverad",
                "Tvåfaktorsinloggning är nu aktiverad på ditt Saldoboken-konto. Från och med nu "
                "behöver du en kod från autentiseringsappen när du loggar in.\n\n"
                "Var det inte du? Kontakta oss omedelbart.")
    return koder


def kontrollera_tvafaktor(db: Session, user: models.User, kod: str) -> bool:
    """Godkänner en kod från appen eller en oanvänd återställningskod."""
    if not user.har_tvafaktor:
        return False
    hemlighet = tvafaktor.dekryptera(user.totp_hemlighet)
    rensad = (kod or "").strip()
    if hemlighet and re.fullmatch(r"\d{3}\s?\d{3}", rensad):
        steg = tvafaktor.kontrollera(hemlighet, rensad, user.totp_senaste_steg)
        if steg is not None:
            user.totp_senaste_steg = steg
            return True
        return False
    # återställningskod
    h = tvafaktor.kod_hash(rensad)
    rad = db.scalar(select(models.Aterstallningskod).where(
        models.Aterstallningskod.user_id == user.id, models.Aterstallningskod.kod_hash == h,
        models.Aterstallningskod.anvand_at.is_(None)))
    if rad is None:
        return False
    rad.anvand_at = nu()
    kvar = kvarvarande_koder(db, user) - 1
    logga(db, "aterstallningskod_anvand", user.organization_id, user_id=user.id,
          text=f"{kvar} koder kvar")
    return True


def kvarvarande_koder(db: Session, user: models.User) -> int:
    return db.scalar(select(func.count(models.Aterstallningskod.id)).where(
        models.Aterstallningskod.user_id == user.id,
        models.Aterstallningskod.anvand_at.is_(None))) or 0


def avaktivera_tvafaktor(db: Session, user: models.User, losenord: str, kod: str) -> None:
    """Kräver både lösenord och kod: en kapad session räcker inte."""
    if not user.har_tvafaktor:
        raise ValidationError("Tvåfaktor är inte aktiverad")
    if not verify_password(losenord or "", user.password_hash):
        raise ValidationError("Lösenordet stämmer inte")
    if not kontrollera_tvafaktor(db, user, kod):
        raise ValidationError("Koden stämmer inte")
    user.totp_hemlighet = None
    user.totp_aktiverad_at = None
    user.totp_senaste_steg = None
    db.query(models.Aterstallningskod).filter(models.Aterstallningskod.user_id == user.id).delete()
    logga(db, "tvafaktor_avaktiverad", user.organization_id, user_id=user.id)
    db.commit()
    mail.skicka(user.email, "Tvåfaktorsinloggning avaktiverad",
                "Tvåfaktorsinloggning har stängts av på ditt Saldoboken-konto.\n\n"
                "Var det inte du? Byt lösenord och kontakta oss omedelbart.")


def regenerera_koder(db: Session, user: models.User, kod: str) -> list[str]:
    if not kontrollera_tvafaktor(db, user, kod):
        raise ValidationError("Koden stämmer inte")
    koder = _nya_koder(db, user)
    logga(db, "aterstallningskoder_nya", user.organization_id, user_id=user.id)
    db.commit()
    return koder


# ---------- medlemskap och roller ----------
def medlemskap(db: Session, user_id: int, org_id: int) -> models.Medlemskap | None:
    return db.scalar(select(models.Medlemskap).where(models.Medlemskap.user_id == user_id,
                                                     models.Medlemskap.organization_id == org_id))


def foretag_for(db: Session, user: models.User) -> list[models.Medlemskap]:
    return list(db.scalars(select(models.Medlemskap).where(models.Medlemskap.user_id == user.id)
                           .join(models.Organization)
                           .order_by(models.Organization.name)))


def medlemmar(db: Session, org_id: int) -> list[models.Medlemskap]:
    return list(db.scalars(select(models.Medlemskap).where(models.Medlemskap.organization_id == org_id)
                           .join(models.User, models.Medlemskap.user_id == models.User.id)
                           .order_by(models.Medlemskap.roll, models.User.email)))


def _antal_agare(db: Session, org_id: int) -> int:
    return db.scalar(select(func.count(models.Medlemskap.id)).where(
        models.Medlemskap.organization_id == org_id, models.Medlemskap.roll == "agare")) or 0


def _krav_agare(db: Session, user: models.User, org_id: int) -> None:
    m = medlemskap(db, user.id, org_id)
    if m is None or m.roll != "agare":
        raise ValidationError("Bara ägare kan hantera medlemmar")


def byt_foretag(db: Session, user: models.User, org_id: int) -> models.Organization:
    m = medlemskap(db, user.id, org_id)
    if m is None:
        raise ValidationError("Du är inte medlem i det företaget")
    if user.organization_id != org_id:
        user.organization_id = org_id
        logga(db, "foretag_bytt", org_id, user_id=user.id, text=m.organization.name)
        db.commit()
    return m.organization


def bjud_in(db: Session, org_id: int, avsandare: models.User, email: str, roll: str) -> models.Inbjudan:
    _krav_agare(db, avsandare, org_id)
    if not avsandare.email_verifierad:
        raise ValidationError("Bekräfta din egen e-postadress innan du bjuder in andra")
    email = normalisera_epost(email)
    if not giltig_epost(email):
        raise ValidationError("Ogiltig e-postadress")
    if roll not in models.ROLLER:
        raise ValidationError("Ogiltig roll")
    befintlig = db.scalar(select(models.User).where(models.User.email == email))
    if befintlig and medlemskap(db, befintlig.id, org_id):
        raise ValidationError(f"{email} är redan medlem")
    senaste = db.scalar(select(func.count(models.Inbjudan.id)).where(
        models.Inbjudan.organization_id == org_id,
        models.Inbjudan.skapad_at > nu() - dt.timedelta(days=1))) or 0
    if senaste >= MAX_INBJUDNINGAR_PER_DYGN:
        raise ValidationError("För många inbjudningar det senaste dygnet. Försök igen i morgon.")
    # en tidigare obesvarad inbjudan till samma adress ersätts
    for gammal in db.scalars(select(models.Inbjudan).where(
            models.Inbjudan.organization_id == org_id, models.Inbjudan.email == email,
            models.Inbjudan.accepterad_at.is_(None), models.Inbjudan.aterkallad_at.is_(None))):
        gammal.aterkallad_at = nu()
    raw = secrets.token_urlsafe(32)
    inb = models.Inbjudan(organization_id=org_id, email=email, roll=roll, token_hash=_sha(raw),
                          skapad_av_id=avsandare.id, skapad_at=nu(), giltig_till=nu() + INBJUDAN_GILTIG)
    db.add(inb)
    db.flush()
    logga(db, "medlem_inbjuden", org_id, user_id=avsandare.id, objekt=("inbjudan", inb.id),
          text=f"{email} som {models.ROLLER[roll].lower()}")
    db.commit()
    org = db.get(models.Organization, org_id)
    mail.skicka(email, f"Inbjudan till {org.name} i Saldoboken",
                f"{avsandare.email} har bjudit in dig till {org.name} i Saldoboken, med rollen "
                f"{models.ROLLER[roll].lower()}.\n\nÖppna länken för att gå med:\n\n"
                f"{mail.lank('/inbjudan/' + raw)}\n\nInbjudan gäller i sju dagar.")
    return inb


def hamta_inbjudan(db: Session, raw: str) -> models.Inbjudan | None:
    if not raw or len(raw) > 100:
        return None
    inb = db.scalar(select(models.Inbjudan).where(models.Inbjudan.token_hash == _sha(raw)))
    if (inb is None or inb.accepterad_at is not None or inb.aterkallad_at is not None
            or _naiv(inb.giltig_till) < nu()):
        return None
    return inb


def acceptera_inbjudan(db: Session, inb: models.Inbjudan, user: models.User) -> models.Medlemskap:
    """Gör användaren till medlem. Adressen måste vara den som bjöds in: en
    vidarebefordrad länk ska inte ge någon annan åtkomst."""
    if normalisera_epost(user.email) != inb.email:
        raise ValidationError(f"Inbjudan gäller {inb.email}. Logga in med den adressen.")
    m = medlemskap(db, user.id, inb.organization_id)
    if m is None:
        m = models.Medlemskap(user_id=user.id, organization_id=inb.organization_id, roll=inb.roll,
                              inbjuden_av_id=inb.skapad_av_id, skapad_at=nu())
        db.add(m)
    inb.accepterad_at = nu()
    # länken kom till inkorgen: adressen är bevisad
    if not user.email_verifierad:
        user.email_verifierad_at = nu()
    user.organization_id = inb.organization_id
    db.flush()
    logga(db, "medlem_ansluten", inb.organization_id, user_id=user.id, objekt=("medlem", user.id),
          text=f"{user.email} som {models.ROLLER[inb.roll].lower()}")
    db.commit()
    return m


def aterkalla_inbjudan(db: Session, org_id: int, andrare: models.User, inbjudan_id: int) -> None:
    _krav_agare(db, andrare, org_id)
    inb = db.get(models.Inbjudan, inbjudan_id)
    if inb is None or inb.organization_id != org_id or inb.accepterad_at or inb.aterkallad_at:
        raise ValidationError("Inbjudan finns inte")
    inb.aterkallad_at = nu()
    logga(db, "inbjudan_aterkallad", org_id, objekt=("inbjudan", inb.id), text=inb.email)
    db.commit()


def vantande_inbjudningar(db: Session, org_id: int) -> list[models.Inbjudan]:
    return [i for i in db.scalars(select(models.Inbjudan).where(
        models.Inbjudan.organization_id == org_id, models.Inbjudan.accepterad_at.is_(None),
        models.Inbjudan.aterkallad_at.is_(None)).order_by(models.Inbjudan.skapad_at.desc()))
        if _naiv(i.giltig_till) >= nu()]


def andra_roll(db: Session, org_id: int, andrare: models.User, user_id: int, roll: str) -> None:
    _krav_agare(db, andrare, org_id)
    if roll not in models.ROLLER:
        raise ValidationError("Ogiltig roll")
    m = medlemskap(db, user_id, org_id)
    if m is None:
        raise ValidationError("Medlemmen finns inte")
    if m.roll == roll:
        return
    if m.roll == "agare" and _antal_agare(db, org_id) <= 1:
        raise ValidationError("Företaget måste ha minst en ägare. Gör någon annan till ägare först.")
    gammal = m.roll
    m.roll = roll
    logga(db, "medlem_roll_andrad", org_id, objekt=("medlem", user_id),
          text=f"{m.user.email}: {models.ROLLER[gammal].lower()} → {models.ROLLER[roll].lower()}")
    db.commit()


def ta_bort_medlem(db: Session, org_id: int, borttagare: models.User, user_id: int) -> None:
    """Ägare kan ta bort andra; vem som helst kan lämna ett företag själv."""
    if user_id != borttagare.id:
        _krav_agare(db, borttagare, org_id)
    m = medlemskap(db, user_id, org_id)
    if m is None:
        raise ValidationError("Medlemmen finns inte")
    if m.roll == "agare" and _antal_agare(db, org_id) <= 1:
        raise ValidationError("Företaget måste ha minst en ägare kvar")
    user = m.user
    db.delete(m)
    # den borttagna ska inte kunna fortsätta i en öppen session i det här företaget
    if user.organization_id == org_id:
        annat = db.scalar(select(models.Medlemskap).where(models.Medlemskap.user_id == user.id,
                                                          models.Medlemskap.organization_id != org_id))
        if annat is not None:
            user.organization_id = annat.organization_id
    logga(db, "medlem_borttagen", org_id, objekt=("medlem", user_id), text=user.email)
    db.commit()


def registrera_medlemskap_vid_nytt_konto(db: Session, user: models.User, org: models.Organization) -> None:
    db.add(models.Medlemskap(user_id=user.id, organization_id=org.id, roll="agare", skapad_at=nu()))
    logga(db, "konto_skapat", org.id, user_id=user.id, text=user.email)
