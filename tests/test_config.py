import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import get_jwt_secret, get_setting, read_env_file
from app.main import app


@pytest.fixture
def no_env_secret(monkeypatch, tmp_path):
    """No JWT_SECRET anywhere: not in the environment, and an empty .env file.

    This also stops a developer's real .env from leaking into the tests.
    """
    monkeypatch.delenv("JWT_SECRET", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    return env_file


# ---------- read_env_file ----------

def test_read_env_file_parses_key_value_lines(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# a comment\n"
        "\n"
        "JWT_SECRET=abc123\n"
        "export SHELL_STYLE=yes\n"
        'QUOTED="two words"\n'
        "SINGLE='x'\n"
        "WITH_EQUALS=a=b=c\n"
        "  SPACES  =  trimmed  \n"
        "no equals sign here\n",
        encoding="utf-8",
    )

    assert read_env_file(env_file) == {
        "JWT_SECRET": "abc123",
        "SHELL_STYLE": "yes",
        "QUOTED": "two words",
        "SINGLE": "x",
        "WITH_EQUALS": "a=b=c",
        "SPACES": "trimmed",
    }


def test_read_env_file_handles_windows_bom(tmp_path):
    """Notepad and PowerShell can add an invisible BOM at the start of the file."""
    env_file = tmp_path / ".env"
    env_file.write_text("JWT_SECRET=abc\n", encoding="utf-8-sig")

    assert read_env_file(env_file) == {"JWT_SECRET": "abc"}


def test_read_env_file_missing_file_gives_empty_dict(tmp_path):
    assert read_env_file(tmp_path / "does-not-exist") == {}


# ---------- get_setting ----------

def test_environment_variable_wins_over_env_file(monkeypatch, no_env_secret):
    no_env_secret.write_text("JWT_SECRET=from-file\n", encoding="utf-8")
    monkeypatch.setenv("JWT_SECRET", "from-environment")

    assert get_setting("JWT_SECRET") == "from-environment"


def test_env_file_is_used_when_environment_variable_is_missing(no_env_secret):
    no_env_secret.write_text("JWT_SECRET=from-file\n", encoding="utf-8")

    assert get_setting("JWT_SECRET") == "from-file"


def test_empty_values_count_as_not_set(monkeypatch, no_env_secret):
    monkeypatch.setenv("JWT_SECRET", "")
    no_env_secret.write_text("JWT_SECRET=\n", encoding="utf-8")

    assert get_setting("JWT_SECRET") is None


# ---------- get_jwt_secret ----------

def test_get_jwt_secret_returns_the_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret")

    assert get_jwt_secret() == "test-secret"


def test_get_jwt_secret_raises_if_missing(no_env_secret):
    with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
        get_jwt_secret()


# ---------- App startup ----------
# `with TestClient(app)` runs the app's startup code, like uvicorn does.

def test_app_refuses_to_start_without_jwt_secret(no_env_secret):
    with pytest.raises(RuntimeError, match="JWT_SECRET is not set"):
        with TestClient(app):
            pass


def test_app_starts_with_jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret")

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


# ---------- Reading the secret once (#59) ----------

def test_get_jwt_secret_is_read_once_and_remembered(monkeypatch, no_env_secret):
    no_env_secret.write_text("JWT_SECRET=first\n", encoding="utf-8")
    assert get_jwt_secret() == "first"

    # Changing .env or the environment later doesn't change it: it was read once.
    no_env_secret.write_text("JWT_SECRET=second\n", encoding="utf-8")
    monkeypatch.setenv("JWT_SECRET", "third")
    assert get_jwt_secret() == "first"

    # Forgetting it (like a server restart) reads it again.
    get_jwt_secret.cache_clear()
    assert get_jwt_secret() == "third"


def test_a_missing_secret_is_not_remembered(monkeypatch, no_env_secret):
    with pytest.raises(RuntimeError):
        get_jwt_secret()

    monkeypatch.setenv("JWT_SECRET", "added-later")
    assert get_jwt_secret() == "added-later"


def test_tokens_do_not_read_env_file_again(monkeypatch, no_env_secret):
    from app.services.auth_service import create_access_token, decode_access_token

    no_env_secret.write_text("JWT_SECRET=from-file\n", encoding="utf-8")
    with TestClient(app):  # startup reads the secret
        calls = []
        real_read = config.read_env_file
        monkeypatch.setattr(config, "read_env_file", lambda path: calls.append(path) or real_read(path))

        decode_access_token(create_access_token("user-1", "player"))

    assert calls == []
