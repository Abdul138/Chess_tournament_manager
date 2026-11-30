from pathlib import Path

from app.config import DATA_DIR
from app.models import User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    """Reads and writes users in users.json."""

    def __init__(self, file_path: Path = DATA_DIR / "users.json") -> None:
        super().__init__(file_path, User)

    def get_by_id(self, user_id: str) -> User | None:
        for user in self.load_all():
            if user.id == user_id:
                return user
        return None

    def get_by_username(self, username: str) -> User | None:
        """Find a user by username, ignoring upper/lower case.

        "Magnus", "magnus" and "MAGNUS" all find the same user (decided in
        issue #22). The username is returned exactly as it was stored.
        """
        wanted = username.casefold()
        for user in self.load_all():
            if user.username.casefold() == wanted:
                return user
        return None

    def add(self, user: User) -> None:
        """Save a new user.

        Raises ValueError, and saves nothing, if the id is already taken or
        the username is taken, ignoring case (so "magnus" can't sign up if
        "Magnus" exists). The username is stored with its capitalization
        unchanged.
        """
        users = self.load_all()
        self._check_new_ids(users, [user])
        wanted = user.username.casefold()
        if any(existing.username.casefold() == wanted for existing in users):
            raise ValueError(f"username {user.username!r} is already taken")
        users.append(user)
        self.save_all(users)
