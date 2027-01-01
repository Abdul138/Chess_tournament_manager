from pathlib import Path

from app.config import DATA_DIR
from app.models import User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    """Reads and writes users in users.json."""

    def __init__(self, file_path: Path = DATA_DIR / "users.json") -> None:
        super().__init__(file_path, User)

    @staticmethod
    def _find_username(users: list[User], username: str) -> User | None:
        """Return the user in users whose username matches, ignoring upper/lower case.

        This is the one place the "usernames ignore case" rule (issue #22) is
        written down: get_by_username and add both use it, so they can never
        disagree about whether two usernames are "the same".

        casefold() is a stronger lower(): it also matches letters such as the
        German "ß" with "ss", so "Straße" and "STRASSE" count as the same.
        """
        wanted = username.casefold()
        for user in users:
            if user.username.casefold() == wanted:
                return user
        return None

    def get_by_username(self, username: str) -> User | None:
        """Find a user by username, ignoring upper/lower case.

        "Magnus", "magnus" and "MAGNUS" all find the same user (decided in
        issue #22). The username is returned exactly as it was stored.
        """
        return self._find_username(self.load_all(), username)

    def add(self, user: User) -> None:
        """Save a new user.

        Raises ValueError, and saves nothing, if the id is already taken or
        the username is taken, ignoring case (so "magnus" can't sign up if
        "Magnus" exists). The username is stored with its capitalization
        unchanged.
        """
        # Hold the file's lock (issue #60), so two sign-ups at the same moment
        # can't both pass the checks and then overwrite each other.
        with self._lock:
            users = self.load_all()
            self._check_new_ids(users, [user])
            if self._find_username(users, user.username) is not None:
                raise ValueError(f"username {user.username!r} is already taken")
            users.append(user)
            self.save_all(users)
