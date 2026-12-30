"""Auth routes: sign up and log in (issue #28).

    POST /auth/register   {"username", "password"}  -> 201 + the new user (no password hash)
    POST /auth/login      {"username", "password"}  -> 200 + {"access_token", "token_type"}

Routes stay thin: the request models below check the *format* of what was
sent (FastAPI answers 422 if it's wrong), auth_service does the real work,
and the routes turn its errors into HTTP status codes.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.repositories.user_repository import UserRepository
from app.services.auth_service import (
    InvalidCredentialsError,
    InvalidPasswordError,
    UsernameTakenError,
    authenticate_user,
    create_access_token,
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
    return UserOut(id=user.id, username=user.username, role=user.role, rating=user.rating)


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
