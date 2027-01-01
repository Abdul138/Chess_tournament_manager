import base64
import hashlib
import hmac
import json
import os
import time

import pytest

from app.config import DATA_DIR, get_jwt_secret
from app.models import User
from app.services import auth_service
from app.services.auth_service import (
    TOKEN_LIFETIME_SECONDS,
    InvalidCredentialsError,
    InvalidPasswordError,
    UsernameTakenError,
    authenticate_user,
    create_access_token,
    decode_access_token,
    hash_password,
    register_user,
    verify_password,
)


# ---------- hash_password ----------

def test_hash_is_not_the_plain_password():
    stored = hash_password("correct horse")

    assert "correct horse" not in stored
    assert stored.startswith("scrypt$")


def test_same_password_gives_different_hashes():
    # A new random salt is used each time.
    assert hash_password("secret") != hash_password("secret")


# ---------- verify_password ----------

def test_right_password_verifies():
    stored = hash_password("secret")

    assert verify_password("secret", stored) is True


def test_wrong_password_does_not_verify():
    stored = hash_password("secret")

    assert verify_password("Secret", stored) is False
    assert verify_password("", stored) is False


def test_empty_and_unicode_passwords_work():
    assert verify_password("", hash_password("")) is True
    assert verify_password("pässwörd♞", hash_password("pässwörd♞")) is True


def test_changed_hash_does_not_verify():
    stored = hash_password("secret")
    prefix, n, r, p, salt, digest = stored.split("$")
    other_digest = hash_password("other").split("$")[-1]

    assert verify_password("secret", "$".join([prefix, n, r, p, salt, other_digest])) is False


@pytest.mark.parametrize(
    "stored",
    [
        "1234",                                   # old plain-text value
        "",
        "scrypt$32768$8$1$onlyfiveparts",
        "bcrypt$32768$8$1$AAAA$AAAA",             # unknown algorithm name
        "scrypt$abc$8$1$AAAA$AAAA",               # n is not a number
        "scrypt$3$8$1$AAAA$AAAA",                 # n must be a power of 2
        "scrypt$32768$8$1$not*base64$AAAA",
        f"scrypt${2**80}$8$1$AAAA$AAAA",          # far too big for scrypt
        f"scrypt${2**30}$8$1$AAAA$AAAA",          # would need too much memory
    ],
)
def test_malformed_stored_hash_returns_false(stored):
    assert verify_password("1234", stored) is False


def test_non_string_stored_hash_returns_false():
    assert verify_password("1234", None) is False


def with_settings(stored, n=None, r=None, p=None, digest=None):
    """Return stored with some of its parts swapped out."""
    prefix, old_n, old_r, old_p, salt, old_digest = stored.split("$")
    parts = [prefix, n or old_n, r or old_r, p or old_p, salt, digest or old_digest]
    return "$".join(str(part) for part in parts)


@pytest.mark.parametrize(
    "changes",
    [
        {"p": 100000},     # huge p: would keep the CPU busy for many seconds
        {"r": 1},          # r must stay at 8
        {"r": 64},
        {"p": 2},          # p must stay at 1
        {"n": 2**13},      # below the minimum strength
        {"n": 2**18},      # above the maximum we allow
        {"n": 2**14 + 1},  # in range but not a power of 2
        {"digest": "AAAA"},  # digest has the wrong length
    ],
)
def test_stored_settings_outside_safe_range_return_false_quickly(changes):
    stored = with_settings(hash_password("secret"), **changes)

    start = time.perf_counter()
    assert verify_password("secret", stored) is False
    assert time.perf_counter() - start < 1


def test_hash_made_with_other_allowed_n_still_verifies():
    """Old hashes keep working if SCRYPT_N is changed later (within the safe range)."""
    salt = os.urandom(16)
    digest = hashlib.scrypt(b"secret", salt=salt, n=2**14, r=8, p=1, dklen=32)
    stored = "$".join(
        ["scrypt", str(2**14), "8", "1",
         base64.b64encode(salt).decode(), base64.b64encode(digest).decode()]
    )

    assert verify_password("secret", stored) is True
    assert verify_password("wrong", stored) is False


# ---------- Sample data ----------

def test_sample_users_have_hashed_passwords():
    """The demo users in data/users.example.json still log in with their old passwords."""
    users = json.loads((DATA_DIR / "users.example.json").read_text(encoding="utf-8"))
    passwords = {"Abdul138": "1234", "Magnus": "4567"}

    for user in users:
        assert user["password_hash"] != passwords[user["username"]]
        assert verify_password(passwords[user["username"]], user["password_hash"])


# ---------- JWT login tokens ----------
# These tests use a made-up test secret, never the real one from .env.

TEST_SECRET = "test-secret-for-the-tests"
START = 1_800_000_000  # a fixed "now" in seconds, so the tests don't depend on the clock


@pytest.fixture
def jwt_env(monkeypatch):
    """Use the test secret and freeze the token clock at START."""
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    monkeypatch.setattr(auth_service, "_now", lambda: START)


def set_clock(monkeypatch, seconds):
    monkeypatch.setattr(auth_service, "_now", lambda: seconds)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_json(data) -> str:
    return b64url(json.dumps(data).encode())


def sign(signing_input: str, secret: str = TEST_SECRET) -> str:
    """Sign like a real JWT library would, to build hand-made tokens."""
    return b64url(hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest())


def hand_made_token(header, payload, secret=TEST_SECRET) -> str:
    signing_input = f"{b64url_json(header)}.{b64url_json(payload)}"
    return f"{signing_input}.{sign(signing_input, secret)}"


def test_token_round_trip(jwt_env):
    token = create_access_token("user-1", "organizer")

    assert decode_access_token(token) == {
        "sub": "user-1",
        "role": "organizer",
        "iat": START,
        "exp": START + TOKEN_LIFETIME_SECONDS,
    }


def test_token_lifetime_is_one_day():
    assert TOKEN_LIFETIME_SECONDS == 24 * 60 * 60


def test_token_has_standard_jwt_shape(jwt_env):
    header_part, payload_part, signature_part = create_access_token("user-1", "player").split(".")

    pad = lambda text: text + "=" * (-len(text) % 4)
    assert json.loads(base64.urlsafe_b64decode(pad(header_part))) == {"alg": "HS256", "typ": "JWT"}
    assert json.loads(base64.urlsafe_b64decode(pad(payload_part)))["sub"] == "user-1"
    # The signature is a normal HS256 signature, so other JWT tools can check it too.
    assert signature_part == sign(f"{header_part}.{payload_part}")


def test_token_is_valid_until_just_before_it_expires(jwt_env, monkeypatch):
    token = create_access_token("user-1", "player")

    set_clock(monkeypatch, START + TOKEN_LIFETIME_SECONDS - 1)
    assert decode_access_token(token)["sub"] == "user-1"


def test_expired_token_is_refused(jwt_env, monkeypatch):
    token = create_access_token("user-1", "player")

    set_clock(monkeypatch, START + TOKEN_LIFETIME_SECONDS)
    with pytest.raises(ValueError, match="expired"):
        decode_access_token(token)


def test_token_signed_with_other_secret_is_refused(jwt_env, monkeypatch):
    token = create_access_token("user-1", "player")

    monkeypatch.setenv("JWT_SECRET", "a-different-secret")
    get_jwt_secret.cache_clear()  # as if the server restarted with the new secret
    with pytest.raises(ValueError, match="signature"):
        decode_access_token(token)


def test_changed_payload_is_refused(jwt_env):
    """A player can't make themselves an organizer by editing the token."""
    header_part, _, signature_part = create_access_token("user-1", "player").split(".")
    forged_payload = b64url_json(
        {"sub": "user-1", "role": "organizer", "iat": START, "exp": START + TOKEN_LIFETIME_SECONDS}
    )

    with pytest.raises(ValueError, match="signature"):
        decode_access_token(f"{header_part}.{forged_payload}.{signature_part}")


def test_alg_none_token_is_refused(jwt_env):
    """A classic attack: claim the token isn't signed at all."""
    payload = {"sub": "user-1", "role": "organizer", "iat": START, "exp": START + 60}
    token = f"{b64url_json({'alg': 'none', 'typ': 'JWT'})}.{b64url_json(payload)}."

    with pytest.raises(ValueError):
        decode_access_token(token)


def test_correctly_signed_token_with_other_alg_is_refused(jwt_env):
    payload = {"sub": "user-1", "role": "player", "iat": START, "exp": START + 60}

    with pytest.raises(ValueError):
        decode_access_token(hand_made_token({"alg": "HS512", "typ": "JWT"}, payload))


@pytest.mark.parametrize(
    "payload",
    [
        {"sub": "user-1", "role": "player", "iat": START},                     # no exp
        {"sub": "user-1", "role": "player", "iat": START, "exp": "tomorrow"},  # exp not a number
        {"sub": "user-1", "role": "player", "iat": START, "exp": True},        # bool is not a time
        {"sub": "user-1", "role": "player", "iat": START, "exp": 1.8e9 + 60},  # float, not whole seconds
        {"role": "player", "iat": START, "exp": START + 60},                   # no sub
        {"sub": 1, "role": "player", "iat": START, "exp": START + 60},         # sub not a string
        {"sub": "user-1", "iat": START, "exp": START + 60},                    # no role
        ["not", "a", "dict"],
    ],
)
def test_correctly_signed_token_with_bad_payload_is_refused(jwt_env, payload):
    with pytest.raises(ValueError):
        decode_access_token(hand_made_token({"alg": "HS256", "typ": "JWT"}, payload))


@pytest.mark.parametrize(
    "token",
    [
        "",
        "abc",
        "a.b",
        "a.b.c.d",
        "..",
        "not base64!.also*not.x",
        "ünï.cödé.sïg",
        None,
        123,
    ],
)
def test_malformed_token_raises_value_error(jwt_env, token):
    with pytest.raises(ValueError):
        decode_access_token(token)


def test_extra_characters_in_signature_are_refused(jwt_env):
    """Only the exact signature text is accepted, not variations of it."""
    token = create_access_token("user-1", "player")

    for changed in (token + "A", token + "=", token[:-1]):
        with pytest.raises(ValueError):
            decode_access_token(changed)


def test_create_token_needs_jwt_secret(monkeypatch, tmp_path):
    from app import config

    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "missing.env")

    with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
        create_access_token("user-1", "player")


# ---------- register_user ----------
# user_repo comes from conftest.py: a UserRepository in a temporary folder.

def test_register_user_saves_a_player_with_a_hashed_password(user_repo):
    user = register_user(user_repo, "Hikaru", "password123")

    saved = user_repo.get_by_id(user.id)
    assert saved == user
    assert saved.username == "Hikaru"
    assert saved.role == "player"  # everyone starts as a player (#28)
    assert saved.rating == 1000
    assert "password123" not in saved.password_hash
    assert verify_password("password123", saved.password_hash)


def test_register_user_gives_each_user_a_different_id(user_repo):
    first = register_user(user_repo, "first", "password123")
    second = register_user(user_repo, "second", "password123")

    assert first.id != second.id


def test_register_user_refuses_a_taken_username_ignoring_case(user_repo):
    register_user(user_repo, "Magnus", "password123")

    with pytest.raises(UsernameTakenError):
        register_user(user_repo, "MAGNUS", "different-password")
    assert len(user_repo.load_all()) == 1


def test_register_user_turns_a_lost_race_into_username_taken(user_repo, monkeypatch):
    # Pretend another request saved "Magnus" right after our own check:
    # the first lookup says "free", later lookups see the real file.
    real_lookup = user_repo.get_by_username
    lookups = []

    def lookup(username):
        lookups.append(username)
        return None if len(lookups) == 1 else real_lookup(username)

    monkeypatch.setattr(user_repo, "get_by_username", lookup)
    user_repo.add(User(id="other", username="Magnus", password_hash="x", role="player"))

    with pytest.raises(UsernameTakenError):
        register_user(user_repo, "magnus", "password123")


def test_register_user_does_not_hide_other_errors_as_username_taken(user_repo, monkeypatch):
    # e.g. a broken users.json: that must not look like "username taken".
    def broken_add(user):
        raise ValueError("users.json is broken")

    monkeypatch.setattr(user_repo, "add", broken_add)

    with pytest.raises(ValueError, match="broken") as error:
        register_user(user_repo, "Magnus", "password123")
    assert not isinstance(error.value, UsernameTakenError)


def test_register_user_refuses_a_password_with_a_broken_character(user_repo):
    with pytest.raises(InvalidPasswordError):
        register_user(user_repo, "Magnus", "abcdefgh\ud800")
    assert user_repo.load_all() == []


# ---------- authenticate_user ----------

def test_authenticate_user_returns_the_user_for_the_right_password(user_repo):
    user = register_user(user_repo, "Magnus", "password123")

    assert authenticate_user(user_repo, "Magnus", "password123") == user


def test_authenticate_user_ignores_username_case(user_repo):
    user = register_user(user_repo, "Magnus", "password123")

    assert authenticate_user(user_repo, "magnus", "password123") == user


def test_authenticate_user_refuses_a_wrong_password(user_repo):
    register_user(user_repo, "Magnus", "password123")

    with pytest.raises(InvalidCredentialsError):
        authenticate_user(user_repo, "Magnus", "wrong-password")


def test_authenticate_user_refuses_an_unknown_username(user_repo):
    with pytest.raises(InvalidCredentialsError):
        authenticate_user(user_repo, "nobody", "password123")


def test_unknown_username_still_checks_a_password(user_repo, monkeypatch):
    # So a wrong username takes as long as a wrong password (no timing leak).
    calls = []
    real_verify = auth_service.verify_password
    monkeypatch.setattr(
        auth_service, "verify_password", lambda plain, stored: calls.append(plain) or real_verify(plain, stored)
    )

    with pytest.raises(InvalidCredentialsError):
        authenticate_user(user_repo, "nobody", "password123")
    assert calls == ["password123"]
