"""Tests for POST /auth/register, POST /auth/login (issue #28) and GET /auth/me (#59)."""

import pytest
from fastapi.testclient import TestClient

from app.config import get_jwt_secret
from app.main import app
from app.models import User
from app.routes.auth import get_user_repository
from app.services import auth_service
from app.services.auth_service import (
    TOKEN_LIFETIME_SECONDS,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

TEST_SECRET = "test-secret-for-the-route-tests"


@pytest.fixture
def client(monkeypatch, user_repo):
    """A test client that uses a test secret and a users.json in a temporary folder.

    `with TestClient(app)` also runs the startup check in main.py.
    """
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    app.dependency_overrides[get_user_repository] = lambda: user_repo
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def register(client, username="Magnus", password="password123"):
    return client.post("/auth/register", json={"username": username, "password": password})


def login(client, username="Magnus", password="password123"):
    return client.post("/auth/login", json={"username": username, "password": password})


# ---------- POST /auth/register ----------

def test_register_creates_a_player(client, user_repo):
    response = register(client)

    assert response.status_code == 201
    body = response.json()
    assert body == {"id": body["id"], "username": "Magnus", "role": "player", "rating": 1000}
    saved = user_repo.get_by_id(body["id"])
    assert saved.username == "Magnus"
    assert verify_password("password123", saved.password_hash)


def test_register_never_returns_the_password_or_its_hash(client):
    response = register(client)

    assert "password_hash" not in response.json()
    assert "password123" not in response.text


def test_register_ignores_a_role_in_the_request(client, user_repo):
    # Users can't make themselves organizers (#28): an extra "role" is ignored.
    response = client.post(
        "/auth/register",
        json={"username": "Sneaky", "password": "password123", "role": "organizer"},
    )

    assert response.status_code == 201
    assert response.json()["role"] == "player"
    assert user_repo.get_by_username("Sneaky").role == "player"


def test_register_refuses_a_taken_username_ignoring_case(client, user_repo):
    register(client, "Magnus")

    response = register(client, "magnus")

    assert response.status_code == 409
    assert response.json() == {"detail": "Username already taken"}
    assert len(user_repo.load_all()) == 1


@pytest.mark.parametrize("username", ["abc", "a" * 20, "Under_score_1", "123"])
def test_register_accepts_valid_usernames(client, username):
    assert register(client, username).status_code == 201


@pytest.mark.parametrize(
    "username",
    [
        "ab",  # too short
        "a" * 21,  # too long
        "has space",
        "dash-name",
        "dot.name",
        "émile",  # only English letters (A–Z, a–z)
        "abc\n",  # a hidden newline at the end
        "",
    ],
)
def test_register_refuses_invalid_usernames(client, user_repo, username):
    response = register(client, username)

    assert response.status_code == 422
    assert user_repo.load_all() == []


def test_register_accepts_an_eight_character_password(client):
    assert register(client, password="12345678").status_code == 201


def test_register_refuses_a_password_shorter_than_eight_characters(client, user_repo):
    response = register(client, password="1234567")

    assert response.status_code == 422
    assert user_repo.load_all() == []


def test_register_refuses_a_password_with_a_broken_character(client, user_repo):
    # "\ud800" is half of a character on its own: valid JSON, but not real text.
    response = client.post(
        "/auth/register",
        content='{"username": "Magnus", "password": "abcdefgh\\ud800"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert user_repo.load_all() == []


def test_validation_errors_do_not_send_the_password_back(client):
    response = register(client, password="secret7")  # too short

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "password"]
    assert "secret7" not in response.text


def test_register_refuses_a_missing_field(client):
    assert client.post("/auth/register", json={"username": "Magnus"}).status_code == 422


# ---------- POST /auth/login ----------

def test_login_returns_a_token_for_the_new_user(client):
    user_id = register(client).json()["id"]

    response = login(client)

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    payload = decode_access_token(body["access_token"])
    assert payload["sub"] == user_id
    assert payload["role"] == "player"


def test_login_ignores_username_case(client):
    register(client, "Magnus")

    assert login(client, "MAGNUS").status_code == 200


def test_login_token_carries_the_stored_role(client, user_repo):
    # Organizers are set by hand in users.json for now (#28).
    user_repo.add(User(id="org-1", username="Boss", password_hash=hash_password("password123"), role="organizer"))

    token = login(client, "Boss").json()["access_token"]

    assert decode_access_token(token)["role"] == "organizer"


def test_wrong_password_and_unknown_username_get_the_same_answer(client):
    register(client)

    wrong_password = login(client, "Magnus", "wrong-password")
    unknown_user = login(client, "Nobody", "password123")

    for response in (wrong_password, unknown_user):
        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid username or password"}
        assert response.headers["www-authenticate"] == "Bearer"


def test_login_refuses_a_missing_field(client):
    assert client.post("/auth/login", json={"username": "Magnus"}).status_code == 422


# ---------- GET /auth/me ----------

def me(client, token):
    return client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})


def token_for(client, username="Magnus", password="password123"):
    """Sign up and log in, and return the login token."""
    register(client, username, password)
    return login(client, username, password).json()["access_token"]


def assert_not_authenticated(response):
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert response.headers["www-authenticate"] == "Bearer"


def test_me_returns_the_logged_in_user(client, user_repo):
    token = token_for(client)

    response = me(client, token)

    assert response.status_code == 200
    user = user_repo.get_by_username("Magnus")
    assert response.json() == {"id": user.id, "username": "Magnus", "role": "player", "rating": 1000}


def test_me_never_returns_the_password_hash(client):
    response = me(client, token_for(client))

    assert "password_hash" not in response.json()
    assert "scrypt" not in response.text


def test_me_accepts_a_lowercase_bearer_scheme(client):
    token = token_for(client)

    response = client.get("/auth/me", headers={"Authorization": f"bearer {token}"})

    assert response.status_code == 200


def test_me_takes_the_role_from_users_json_not_from_the_token(client, user_repo):
    # Made an organizer by hand after logging in: it counts straight away (#59).
    token = token_for(client)
    user = user_repo.get_by_username("Magnus")
    user_repo.save_all([user.model_copy(update={"role": "organizer"})])

    response = me(client, token)

    assert decode_access_token(token)["role"] == "player"
    assert response.json()["role"] == "organizer"


def test_me_without_a_token_is_refused(client):
    assert_not_authenticated(client.get("/auth/me"))


@pytest.mark.parametrize(
    "header",
    [
        "",
        "Bearer",
        "Bearer ",
        "Basic dXNlcjpwYXNz",  # another login scheme
        "Bearer not-a-token",
        "Bearer a.b.c",
    ],
)
def test_me_with_a_malformed_header_is_refused(client, header):
    assert_not_authenticated(client.get("/auth/me", headers={"Authorization": header}))


def test_me_with_a_changed_token_is_refused(client):
    token = token_for(client)
    header, payload, signature = token.split(".")
    changed_signature = ("A" if signature[0] != "A" else "B") + signature[1:]

    assert_not_authenticated(me(client, f"{header}.{payload}.{changed_signature}"))


def test_me_with_a_token_signed_with_another_secret_is_refused(client, monkeypatch, user_repo):
    register(client)
    user = user_repo.get_by_username("Magnus")
    monkeypatch.setenv("JWT_SECRET", "some-other-secret")
    get_jwt_secret.cache_clear()
    forged = create_access_token(user.id, "organizer")
    monkeypatch.setenv("JWT_SECRET", TEST_SECRET)
    get_jwt_secret.cache_clear()

    assert_not_authenticated(me(client, forged))


def test_me_with_an_expired_token_is_refused(client, monkeypatch):
    token = token_for(client)
    issued_at = decode_access_token(token)["iat"]

    monkeypatch.setattr(auth_service, "_now", lambda: issued_at + TOKEN_LIFETIME_SECONDS)

    assert_not_authenticated(me(client, token))


def test_me_for_a_user_who_no_longer_exists_is_refused(client, user_repo):
    token = token_for(client)
    user_repo.save_all([])  # the user was removed from users.json

    assert_not_authenticated(me(client, token))


def test_docs_offer_the_authorize_button_for_me(client):
    # HTTPBearer puts a "bearer" security scheme in the OpenAPI schema; /docs
    # turns it into the Authorize button (decided in #59).
    schema = client.get("/openapi.json").json()

    assert schema["components"]["securitySchemes"]["HTTPBearer"] == {"type": "http", "scheme": "bearer"}
    assert schema["paths"]["/auth/me"]["get"]["security"] == [{"HTTPBearer": []}]
    assert "security" not in schema["paths"]["/auth/login"]["post"]
