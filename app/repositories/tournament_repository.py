from pathlib import Path

from app.config import DATA_DIR
from app.models import Tournament
from app.repositories.base import BaseRepository


class TournamentRepository(BaseRepository[Tournament]):
    """Reads and writes tournaments in tournaments.json."""

    def __init__(self, file_path: Path = DATA_DIR / "tournaments.json") -> None:
        super().__init__(file_path, Tournament)

    def update(self, tournament: Tournament) -> None:
        """Replace the stored tournament that has the same id.

        Raises ValueError if there is no tournament with that id.
        """
        self._replace(tournament)

    def delete(self, tournament_id: str) -> None:
        """Remove the stored tournament with this id, permanently.

        Raises ValueError, and changes nothing, if there is no tournament
        with that id.
        """
        self._delete(tournament_id)
