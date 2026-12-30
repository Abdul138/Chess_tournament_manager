"""Auth service: password hashing, JWT login tokens, registering and logging in.

The password part comes first, then the JWT part, then register_user and
authenticate_user, which the /auth routes use.

We never store a user's real password. Instead we store a *hash*: the result
of running the password through a one-way function. At login we hash the
password the user typed in the same way and compare the two results.

We use scrypt, which is built into Python's hashlib (decided in issue #9, so
no extra dependency is needed). scrypt is deliberately slow and uses a lot of
memory, so guessing passwords by brute force is expensive.

A random "salt" is mixed in for every password, so two users with the same
password still get different hashes.

A stored hash looks like this (one line, split by "$"):

    scrypt$32768$8$1$<salt in base64>$<hash in base64>
    ^name  ^n    ^r ^p

Storing n, r and p next to the hash means we can make hashing stronger later
without breaking passwords that were already saved.
"""

import base64
import functools
import hashlib
import hmac
import json
import re
import secrets
import time
from uuid import uuid4

from app.config import get_jwt_secret
from app.models import User
from app.repositories.user_repository import UserRepository

# ---------- Settings ----------
# n = CPU/memory cost, r = block size, p = parallelism. Memory used is about
# 128 * n * r bytes, so these values use 32 MiB per hash.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
HASH_BYTES = 32

# verify_password reads n, r and p back out of the stored hash. A broken or
# tampered hash could ask for huge values and keep the server busy for
# seconds or minutes, so we only accept a safe range: n may be raised later
# (up to 2**17), while r and p must stay at the values above.
MIN_N = 2**14
MAX_N = 2**17
# hashlib refuses to use more than 32 MiB unless we raise the limit. This is
# enough for MAX_N (128 MiB); today's settings only use 32 MiB.
MAX_MEMORY = 256 * 1024 * 1024

PREFIX = "scrypt"


def _scrypt(plain: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        plain.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=MAX_MEMORY, dklen=HASH_BYTES,
    )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def hash_password(plain: str) -> str:
    """Turn a password into a salted hash that is safe to store in User.password_hash.

    Password rules (e.g. minimum length) are not checked here; the
    registration route will do that later (decided in issue #9).
    """
    salt = secrets.token_bytes(SALT_BYTES)  # a new random salt every time
    digest = _scrypt(plain, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"{PREFIX}${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(plain: str, stored_hash: str) -> bool:
    """Return True if plain is the password that stored_hash was made from.

    Returns False (instead of crashing) if stored_hash isn't in our format,
    for example an old plain-text value, or if its settings are outside the
    safe range above.
    """
    if not isinstance(stored_hash, str):
        return False
    try:
        prefix, n_text, r_text, p_text, salt_b64, digest_b64 = stored_hash.split("$")
        n, r, p = int(n_text), int(r_text), int(p_text)
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(digest_b64, validate=True)
    except ValueError:
        # Wrong number of parts, n/r/p not whole numbers, or bad base64.
        return False

    # Check everything cheap *before* doing the expensive scrypt work.
    if prefix != PREFIX or len(expected) != HASH_BYTES:
        return False
    if not MIN_N <= n <= MAX_N or r != SCRYPT_R or p != SCRYPT_P:
        return False

    try:
        actual = _scrypt(plain, salt, n, r, p)
    except ValueError:
        # e.g. n is not a power of 2, or the password can't be encoded.
        return False
    # compare_digest takes the same time whether the first byte or the last
    # byte differs, so an attacker can't learn the hash by timing us.
    return hmac.compare_digest(actual, expected)


# =====================================================================
# JWT login tokens
# =====================================================================
# After logging in, a user gets a *token*: a short piece of text they send
# with every request, so the server knows who they are without asking for
# the password again. We use the JWT format with HS256 signing, built with
# Python's own hmac and hashlib instead of a package like PyJWT (decided in
# issue #21). A token has three parts separated by dots:
#
#     <header>.<payload>.<signature>
#
# - header:    {"alg": "HS256", "typ": "JWT"}, the signing method
# - payload:   {"sub": user id, "role": ..., "iat": issued at, "exp": expires at}
# - signature: HMAC-SHA256 of "<header>.<payload>", made with JWT_SECRET
#
# Each part is JSON (or raw bytes) encoded as base64url without "=" padding.
# The payload is NOT encrypted: anyone can read it. What the signature gives
# us is that nobody can *change* it (e.g. turn a player into an organizer)
# without knowing JWT_SECRET, because the signature would no longer match.

TOKEN_LIFETIME_SECONDS = 24 * 60 * 60  # 1 day, no refresh tokens (decided in #21)
JWT_HEADER = {"alg": "HS256", "typ": "JWT"}

# The characters base64url may contain (no "=" padding in JWTs).
_BASE64URL_PART = re.compile(r"[A-Za-z0-9_-]+")


def _now() -> int:
    """The current time in whole seconds. Tests replace this to "travel in time"."""
    return int(time.time())


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    if not _BASE64URL_PART.fullmatch(text):
        raise ValueError("invalid token")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _json_part(data: dict) -> str:
    # separators without spaces keep the token short.
    return _b64url_encode(json.dumps(data, separators=(",", ":")).encode("utf-8"))


def _sign(signing_input: str, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), signing_input.encode("utf-8"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def create_access_token(user_id: str, role: str) -> str:
    """Make a signed token saying "this is user_id, with this role".

    The token is valid for TOKEN_LIFETIME_SECONDS (1 day). It is signed with
    JWT_SECRET from config.py (RuntimeError if it is missing, which the
    startup check in main.py already prevents).
    """
    issued_at = _now()
    payload = {
        "sub": user_id,  # "subject": who the token is about (standard JWT name)
        "role": role,
        "iat": issued_at,
        "exp": issued_at + TOKEN_LIFETIME_SECONDS,
    }
    signing_input = f"{_json_part(JWT_HEADER)}.{_json_part(payload)}"
    return f"{signing_input}.{_sign(signing_input, get_jwt_secret())}"


def decode_access_token(token: str) -> dict:
    """Check a token and return its payload: {"sub", "role", "iat", "exp"}.

    Raises ValueError if the token is not in our format, has been changed,
    was signed with a different secret, or has expired. (Like
    create_access_token, it raises RuntimeError if JWT_SECRET is missing.)
    """
    if not isinstance(token, str):
        raise ValueError("invalid token")
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("invalid token")
    header_part, payload_part, signature_part = parts

    # 1. Check the signature FIRST, before trusting anything inside the token.
    #    We compare the encoded text, so there is exactly one valid spelling.
    #    compare_digest takes the same time wherever the texts differ, so an
    #    attacker can't work out the right signature by timing us. (We compare
    #    bytes, because compare_digest refuses text with non-ASCII letters.)
    expected = _sign(f"{header_part}.{payload_part}", get_jwt_secret())
    if not hmac.compare_digest(expected.encode("utf-8"), signature_part.encode("utf-8")):
        raise ValueError("invalid token signature")

    # 2. The signature matches, so we made this token. Read it.
    #    (json.loads raises ValueError for bad JSON, which is what we want.)
    header = json.loads(_b64url_decode(header_part))
    payload = json.loads(_b64url_decode(payload_part))
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ValueError("invalid token")
    if not isinstance(payload, dict):
        raise ValueError("invalid token")

    expires_at = payload.get("exp")
    # bool is a kind of int in Python, so rule it out explicitly.
    if not isinstance(expires_at, int) or isinstance(expires_at, bool):
        raise ValueError("invalid token")
    if not isinstance(payload.get("sub"), str) or not isinstance(payload.get("role"), str):
        raise ValueError("invalid token")

    # 3. Is it still valid?
    if _now() >= expires_at:
        raise ValueError("token has expired")
    return payload


# =====================================================================
# Registering and logging in
# =====================================================================
# These two functions are what the /auth routes call. They hold the rules
# (decided in issue #28); the routes only turn HTTP requests into calls and
# errors into HTTP status codes. Username and password *format* rules
# (length, allowed characters) are checked by the route's request model
# before we get here.

# Everyone signs up as a player. Organizers are set by hand in
# data/users.json for now, so users can't pick their own role (#28).
DEFAULT_ROLE = "player"


class UsernameTakenError(ValueError):
    """Raised by register_user when the username is already in use."""


class InvalidPasswordError(ValueError):
    """Raised by register_user when the password isn't real text.

    JSON can carry a broken character such as "\\ud800" (half of a
    character on its own). It can't be turned into bytes for hashing, so we
    refuse it instead of crashing.
    """


class InvalidCredentialsError(ValueError):
    """Raised by authenticate_user for a wrong username OR a wrong password.

    It is the same error for both on purpose, so the login route can't give
    away which usernames exist (decided in #28).
    """


@functools.cache
def _dummy_hash() -> str:
    """A real hash of a random password, made once and then reused.

    authenticate_user checks the password against this when the username
    doesn't exist, so a wrong username takes as long as a wrong password.
    Otherwise an attacker could time the login and learn which usernames exist.
    """
    return hash_password(secrets.token_hex(16))


def register_user(user_repo: UserRepository, username: str, password: str) -> User:
    """Create a new player account and return it.

    The password is hashed before saving; the plain password is never stored.
    Raises UsernameTakenError if the username is taken, ignoring upper/lower
    case (UserRepository checks this, see #22), and InvalidPasswordError if
    the password contains a broken character.
    """
    try:
        password.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InvalidPasswordError("password contains an invalid character") from error
    if user_repo.get_by_username(username) is not None:
        raise UsernameTakenError(f"username {username!r} is already taken")
    user = User(
        id=uuid4().hex,  # a random, unique id like "3f2b9c..."
        username=username,
        password_hash=hash_password(password),
        role=DEFAULT_ROLE,
    )
    try:
        user_repo.add(user)
    except ValueError as error:
        # Someone else may have taken the name between our check and the save.
        # Only call it "taken" if that is really what happened; any other
        # error (e.g. a broken users.json) is passed on unchanged.
        if user_repo.get_by_username(username) is None:
            raise
        raise UsernameTakenError(str(error)) from error
    return user


def authenticate_user(user_repo: UserRepository, username: str, password: str) -> User:
    """Return the user if username and password are right.

    The username ignores upper/lower case, like everywhere else (#22).
    Raises InvalidCredentialsError otherwise, whichever of the two was wrong.
    """
    user = user_repo.get_by_username(username)
    if user is None:
        verify_password(password, _dummy_hash())  # same work as a real check, result ignored
        raise InvalidCredentialsError("invalid username or password")
    if not verify_password(password, user.password_hash):
        raise InvalidCredentialsError("invalid username or password")
    return user
