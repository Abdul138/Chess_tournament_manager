"""App settings: file paths and secrets.

Secrets such as JWT_SECRET must never be committed to Git, so they are read
from the environment instead (decided in issue #21):

1. An **environment variable** always wins, e.g. `JWT_SECRET=... uvicorn ...`
   or a value set by the hosting service.
2. Otherwise we look in the `.env` file in the project root. `.env` is
   gitignored, so each developer keeps their own copy on their machine.

We read `.env` with a few lines of our own code instead of adding a package
like python-dotenv (also decided in #21).
"""

import functools
import os
from pathlib import Path

# config.py lives in app/, so go up one more level to the project root.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
ENV_FILE = PROJECT_ROOT / ".env"


# ---------- Reading .env ----------

def read_env_file(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines from a .env file into a dict.

    - Blank lines and lines starting with # are skipped.
    - An optional `export ` in front of the key is allowed (shell style).
    - Matching quotes around the value are removed: KEY="a b" gives `a b`.
    - Lines without an = sign are ignored.
    - There are no inline comments: in `KEY=abc # note` the value is
      `abc # note`, so put comments on their own line.

    The file is read as UTF-8; "utf-8-sig" also skips the invisible marker
    (BOM) that some Windows editors put at the start of a file.

    Returns an empty dict if the file doesn't exist.
    """
    if not path.is_file():
        return {}

    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)  # split on the first = only
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def get_setting(name: str, env_file: Path | None = None) -> str | None:
    """Return a setting from the environment, or else from .env, or None.

    env_file defaults to ENV_FILE (tests pass a temporary file instead).
    An empty value counts as "not set".
    """
    value = os.environ.get(name)
    if value:
        return value
    return read_env_file(env_file or ENV_FILE).get(name) or None


# ---------- Secrets ----------

@functools.cache
def get_jwt_secret(env_file: Path | None = None) -> str:
    """Return the secret used to sign login tokens (JWTs).

    Raises RuntimeError if JWT_SECRET is missing or empty. main.py calls this
    when the app starts, so the server refuses to start without a secret
    (decided in #21) instead of failing later when someone logs in.

    @functools.cache makes Python remember the answer after the first call,
    so the environment and .env are read once at startup, not again for
    every login token (#59). Two things follow from that:
    - A failed call (RuntimeError) is not remembered, so the app still
      refuses to start, and works once the secret is added.
    - A new JWT_SECRET is only picked up when the server restarts. Tests that
      change the secret call `get_jwt_secret.cache_clear()` (see conftest.py).

    App code calls it with no arguments. The cache remembers one answer per
    argument, so env_file is only for tests that read a specific file.
    """
    secret = get_setting("JWT_SECRET", env_file)
    if not secret:
        raise RuntimeError(
            "JWT_SECRET is not set. Add a line like JWT_SECRET=<long random text> "
            "to the .env file in the project root (see README.md), "
            "or set it as an environment variable."
        )
    return secret
