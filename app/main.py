from contextlib import asynccontextmanager

from fastapi import FastAPI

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
app.include_router(auth.router)  # /auth/register and /auth/login


@app.get("/health")
def health() -> dict[str, str]:
    """Simple check that the server is running."""
    return {"status": "ok"}
