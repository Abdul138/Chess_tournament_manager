import pytest

from app.config import get_jwt_secret
from app.repositories.game_repository import GameRepository
from app.repositories.tournament_repository import TournamentRepository
from app.repositories.user_repository import UserRepository
from app.services.tournament_service import TournamentService


@pytest.fixture(autouse=True)
def forget_jwt_secret():
    """Make every test read JWT_SECRET fresh.

    get_jwt_secret remembers the secret after its first call (#59), so
    without this a secret set by one test would leak into the next one.
    autouse=True means every test uses this fixture without asking for it.
    """
    get_jwt_secret.cache_clear()
    yield
    get_jwt_secret.cache_clear()


@pytest.fixture
def user_repo(tmp_path):
    """A user repository that writes to a temporary folder, not the real data/."""
    return UserRepository(tmp_path / "users.json")


@pytest.fixture
def tournament_repo(tmp_path):
    """A tournament repository that writes to a temporary folder, not the real data/."""
    return TournamentRepository(tmp_path / "tournaments.json")


@pytest.fixture
def game_repo(tmp_path):
    """A game repository that writes to a temporary folder, not the real data/."""
    return GameRepository(tmp_path / "games.json")


@pytest.fixture
def tournament_service(tournament_repo, game_repo, user_repo):
    """A tournament service that uses the temporary-folder repositories."""
    return TournamentService(tournament_repo, game_repo, user_repo)
