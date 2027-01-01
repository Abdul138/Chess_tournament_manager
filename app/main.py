from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import get_jwt_secret
from app.routes import auth


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Code that runs once when the server starts (before `yield`).

    We check the settings here so a missing JWT_SECRET stops the server
    straight away with a clear error, instead of failing later when someone
    tries to log in (decided in issue #21).
    """
    get_jwt_secret()  # raises RuntimeError if JWT_SECRET is missing
    yield


app = FastAPI(title="Chess Tournament Manager", lifespan=lifespan)
app.include_router(auth.router)  # /auth/register, /auth/login and /auth/me


@app.exception_handler(RequestValidationError)
async def validation_error_without_input(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Answer 422 like FastAPI normally does, but without the "input" field.

    By default FastAPI copies what the user sent into the error, so a password
    that is too short would be sent straight back in the answer. A broken
    character in it (like "\\ud800") would even crash the answer with a 500.
    Leaving "input" out avoids both (found in review of #28).
    """
    errors = [{key: value for key, value in error.items() if key != "input"} for error in exc.errors()]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": jsonable_encoder(errors)},
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Simple check that the server is running."""
    return {"status": "ok"}
