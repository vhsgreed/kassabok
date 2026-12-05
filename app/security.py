"""Password hashing (bcrypt), signed session cookies and CSRF helpers."""
from __future__ import annotations

import secrets
import time

import base64
import hashlib

import bcrypt
from itsdangerous import URLSafeSerializer

from .config import get_settings


# bcrypt hanterar bara 72 bytes. Längre lösenord gav tidigare ett 500-fel vid
# registrering (bcrypt 5 kastar ValueError) eller, på äldre bcrypt, tyst
# avhuggning. Vi hashar därför först med sha256 och base64-kodar resultatet, vilket
# ger en fast längd på 44 bytes. Alla lösenord fungerar, oavsett längd.
def _forbered(password: str) -> bytes:
    return base64.b64encode(hashlib.sha256(password.encode("utf-8")).digest())


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_forbered(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Kontrollerar lösenordet. Äldre hashar (utan sha256-steget) accepteras
    fortfarande, så att ingen låses ute av bytet."""
    try:
        h = password_hash.encode("utf-8")
        if bcrypt.checkpw(_forbered(password), h):
            return True
        return bcrypt.checkpw(password.encode("utf-8")[:72], h)
    except (ValueError, TypeError):
        return False


def behover_omhashning(password: str, password_hash: str) -> bool:
    """True om hashen gjordes före sha256-steget. Anropas efter en lyckad
    inloggning, så att kontot tyst uppgraderas till det nya formatet."""
    try:
        return not bcrypt.checkpw(_forbered(password), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def sign_session(data: dict) -> str:
    ser = URLSafeSerializer(get_settings().secret_key, salt="bokfor-session")
    payload = dict(data)
    payload["exp"] = int(time.time()) + get_settings().session_max_age
    return ser.dumps(payload)


def unsign_session(token: str) -> dict | None:
    ser = URLSafeSerializer(get_settings().secret_key, salt="bokfor-session")
    try:
        data = ser.loads(token)
    except Exception:  # BadSignature, Unicode-fel, trasig base64 — allt är förkastat
        return None
    exp = data.pop("exp", None)
    if not isinstance(exp, int) or exp < int(time.time()):
        return None  # utgången eller gammal cookie utan exp — förkastas
    return data


def new_csrf_token() -> str:
    return secrets.token_hex(16)


def csrf_ok(session: dict | None, form_token: object) -> bool:
    if not session or not form_token:
        return False
    return secrets.compare_digest(str(session.get("csrf", "")).encode(), str(form_token).encode())


# Ett färdigt hash att verifiera mot när e-postadressen inte finns, så att
# svarstiden blir densamma oavsett om kontot existerar (kontouppräkning).
DUMMY_HASH = "$2b$12$C6UzMDM.H6dfI/f/IKcEeO3Qh.2m1sFhLqQ9e0VtHkPVOsM1Ff8Iq"
