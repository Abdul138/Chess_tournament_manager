"""Auth routes: sign up, log in and "who am I?" (issues #28 and #59).

    POST /auth/register   {"username", "password"}  -> 201 + the new user (no password hash)
    POST /auth/login      {"username", "password"}  -> 200 + {"access_token", "token_type"}
    GET  /auth/me         header "Authorization: Bearer <token>"  -> 200 + the logged-in user

`get_current_user` (below) is the reusable piece behind /auth/me: any route
that needs to know who is calling can ask for it with `Depends`.

Routes stay thin: the request models below check the *format* of what was
sent (FastAPI answers 422 if it's wrong), auth_service does the real work,
and the routes turn its errors into HTTP status codes.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.models import User
from app.repositories.user_repository import UserRepository
from app.services.auth_service import (
    InvalidCredentialsError,
    InvalidPasswordError,
    UsernameTakenError,
    authenticate_user,
    create_access_token,
    decode_access_token,
    register_user,
)

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------- Dependencies ----------

def get_user_repository() -> UserRepository:
    """The repository the routes use: the real data/users.json.

    FastAPI calls this for every request (see `Depends` below). Tests swap it
    for a repository in a temporary folder with `app.dependency_overrides`.
    """
    return UserRepository()


UserRepo = Annotated[UserRepository, Depends(get_user_repository)]


# HTTPBearer reads the "Authorization: Bearer <token>" header. It also adds
# the 🔒 Authorize button to /docs: paste a token from /auth/login there and
# the docs page sends it with every request (decided in #59).
# auto_error=False means it hands us None instead of answering by itself, so
# every kind of bad login below gets exactly the same 401 answer.
bearer_scheme = HTTPBearer(auto_error=False)


def _not_authenticated() -> HTTPException:
    """The one 401 answer for every kind of missing or bad token.

    We don't say *what* was wrong (missing, expired, forged...), the same
    way login doesn't say whether the username or the password was wrong.
    """
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},  # the standard header for a 401
    )


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    user_repo: UserRepo,
) -> User:
    """Return the user who sent this request, or answer 401.

    1. Read the token from the Authorization header.
    2. Check it with decode_access_token (signature and expiry).
    3. Load the user from users.json by the id inside the token.

    The user is loaded fresh every time, so their role comes from users.json
    and not from the token (decided in #59): an organizer you set by hand
    counts straight away, without logging in again. A token for a user who
    no longer exists is refused.
    """
    if credentials is None:  # no header, or not a "Bearer" one
        raise _not_authenticated()
    try:
        payload = decode_access_token(credentials.credentials)
    except ValueError:  # changed, signed with another secret, expired or not a token at all
        raise _not_authenticated() from None  # "from None": the 401 is the whole story
    user = user_repo.get_by_id(payload["sub"])
    if user is None:
        raise _not_authenticated()
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


# ---------- Request and response bodies ----------

class RegisterRequest(BaseModel):
    # 3–20 characters: English letters, digits and _ (decided in #28).
    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    # At least 8 characters, no other rules for now (decided in #28).
    password: str = Field(min_length=8)


class LoginRequest(BaseModel):
    # No format rules here: a wrong username simply doesn't log in.
    username: str
    password: str


class UserOut(BaseModel):
    """What we send back about a user. Never includes password_hash."""

    id: str
    username: str
    role: str
    rating: int

    @classmethod
    def from_user(cls, user: User) -> "UserOut":
        return cls(id=user.id, username=user.username, role=user.role, rating=user.rating)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------- Routes ----------

@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut)
def register(body: RegisterRequest, user_repo: UserRepo) -> UserOut:
    """Create a player account. Everyone starts as a `player` (#28)."""
    try:
        user = register_user(user_repo, body.username, body.password)
    except UsernameTakenError:
        # 409 Conflict: the request is fine, but clashes with an existing user.
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Username already taken")
    except InvalidPasswordError:
        # A fixed message, so the password is never sent back in the answer.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Password contains an invalid character"
        )
    return UserOut.from_user(user)


@router.post("/login", response_model=TokenOut)
def login(body: LoginRequest, user_repo: UserRepo) -> TokenOut:
    """Check the password and hand out a login token, valid for 1 day."""
    try:
        user = authenticate_user(user_repo, body.username, body.password)
    except InvalidCredentialsError:
        # Same message for a wrong username and a wrong password (#28).
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Bearer"},  # the standard header for a 401
        )
    return TokenOut(access_token=create_access_token(user.id, user.role))


@router.get("/me", response_model=UserOut)
def me(current_user: CurrentUser) -> UserOut:
    """Show the logged-in user (from the token in the Authorization header)."""
    return UserOut.from_user(current_user)
