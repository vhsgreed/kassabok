"""Tvåfaktorsinloggning med autentiseringsapp (TOTP, RFC 6238).

Egen implementation i stället för ett beroende: algoritmen är ett tjugotal
rader och testas mot RFC 6238:s egna testvektorer.

Säkerhetsval:
* Hemligheten är 160 bitar och lagras **krypterad** (Fernet) med en nyckel
  härledd ur BOKFOR_SECRET_KEY. Den som läser databasen kan alltså inte
  generera koder. Byts BOKFOR_SECRET_KEY måste användarna aktivera 2FA på nytt
  (eller logga in med en återställningskod).
* Koden jämförs i konstant tid och accepteras ett steg (30 s) före och efter,
  för klockdrift.
* **Återspelning stoppas:** varje steg får bara användas en gång per användare.
  En kod som snappats upp över axeln fungerar inte en andra gång.
* Återställningskoderna lagras bara som sha256 och gäller en gång var.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings

STEG = 30
SIFFROR = 6
FONSTER = 1          # antal steg före/efter som accepteras
ANTAL_ATERSTALLNINGSKODER = 10


# ---------- kryptering av hemligheten ----------
def _fernet() -> Fernet:
    nyckel = hashlib.sha256(b"saldoboken-totp-v1|" + get_settings().secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(nyckel))


def kryptera(hemlighet: str) -> str:
    return "v1:" + _fernet().encrypt(hemlighet.encode()).decode()


def dekryptera(lagrad: str | None) -> str | None:
    if not lagrad or not lagrad.startswith("v1:"):
        return None
    try:
        return _fernet().decrypt(lagrad[3:].encode()).decode()
    except InvalidToken:
        return None     # t.ex. efter byte av BOKFOR_SECRET_KEY


# ---------- TOTP ----------
def ny_hemlighet() -> str:
    """160 slumpbitar, base32 utan utfyllnad (det format apparna förväntar sig)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(hemlighet: str, raknare: int) -> str:
    nyckel = base64.b32decode(hemlighet + "=" * (-len(hemlighet) % 8), casefold=True)
    digest = hmac.new(nyckel, struct.pack(">Q", raknare), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    kod = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10**SIFFROR
    return f"{kod:0{SIFFROR}d}"


def aktuellt_steg(nu: float | None = None) -> int:
    return int((time.time() if nu is None else nu) // STEG)


def kod_for_steg(hemlighet: str, steg: int) -> str:
    return _hotp(hemlighet, steg)


def kontrollera(hemlighet: str, kod: str, senaste_steg: int | None, nu: float | None = None) -> int | None:
    """Returnerar steget som matchade, eller None.

    Anroparen sparar det returnerade steget som användarens senaste, så att samma
    kod inte kan användas igen."""
    kod = "".join(c for c in (kod or "") if c.isdigit())
    if len(kod) != SIFFROR:
        return None
    mitt = aktuellt_steg(nu)
    traff = None
    for steg in range(mitt - FONSTER, mitt + FONSTER + 1):
        # gå igenom alla steg (inte break) så att tiden inte avslöjar vilket som matchade
        if hmac.compare_digest(_hotp(hemlighet, steg), kod) and (senaste_steg is None or steg > senaste_steg):
            traff = steg
    return traff


def otpauth_uri(hemlighet: str, email: str, utgivare: str = "Saldoboken") -> str:
    etikett = quote(f"{utgivare}:{email}")
    return (f"otpauth://totp/{etikett}?secret={hemlighet}&issuer={quote(utgivare)}"
            f"&algorithm=SHA1&digits={SIFFROR}&period={STEG}")


def qr_svg(data: str) -> str:
    """QR-kod som inbäddad SVG (ingen extern bild, fungerar med vår CSP)."""
    import segno
    return segno.make(data, error="m").svg_inline(scale=5, border=2, dark="#111827", light="#ffffff")


def formatera_hemlighet(hemlighet: str) -> str:
    """ABCD EFGH IJKL ... — lättare att skriva in för hand."""
    return " ".join(hemlighet[i:i + 4] for i in range(0, len(hemlighet), 4))


# ---------- återställningskoder ----------
def nya_aterstallningskoder() -> list[str]:
    """Tio koder på formen 4f7c-9a21-bb03 (48 bitar var)."""
    return ["-".join(secrets.token_hex(2) for _ in range(3)) for _ in range(ANTAL_ATERSTALLNINGSKODER)]


def kod_hash(kod: str) -> str:
    normaliserad = "".join(c for c in (kod or "").lower() if c in "0123456789abcdef")
    return hashlib.sha256(("saldoboken-aterstallning|" + normaliserad).encode()).hexdigest()
