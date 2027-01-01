import json
import os
import tempfile
import stat
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel

# ---------- One lock per JSON file (issue #60) ----------
# Every change works like this: read the whole file, change the list, write
# the whole file back. FastAPI runs requests on several threads at once, so
# without a lock two sign-ups could both read the old file, and the second
# write would wipe out the first user.
#
# A lock lets only one thread at a time through a read-change-write. The
# routes make a *new* repository object for every request, so the lock can't
# live on the object: all repositories for the same file share one lock,
# kept in this dictionary.
#
# RLock ("re-entrant lock") means a thread that already holds the lock can
# take it again, e.g. when _add_all calls save_all while holding it.
#
# This protects one server process, which is what `uvicorn app.main:app`
# runs. Several processes would need a real database (out of scope, #60).
_file_locks: dict[Path, threading.RLock] = {}
_file_locks_guard = threading.Lock()  # protects the dictionary itself


def _lock_for(file_path: Path) -> threading.RLock:
    """Return the lock for this file, the same one for every repository using it."""
    key = file_path.resolve()  # so "data/users.json" and its full path match
    with _file_locks_guard:
        return _file_locks.setdefault(key, threading.RLock())


# New files get the usual permissions for this computer (the "umask" setting).
# os.umask can only be read by setting it, so we do that once, at import time.
_UMASK = os.umask(0)
os.umask(_UMASK)

# On Windows, os.replace fails with PermissionError while another thread has
# the file open for reading. Reads are quick, so we wait a moment and retry.
_REPLACE_ATTEMPTS = 10
_REPLACE_WAIT_SECONDS = 0.01


def _replace_file(source: str, target: Path) -> None:
    """os.replace, retried briefly if Windows says the file is in use."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_WAIT_SECONDS)


def _fsync_folder(folder: Path) -> None:
    """Ask the disk to save the folder's list of files too.

    After os.replace the *folder* records which file is "users.json". On
    Linux and macOS we save that as well, so a power cut can't bring the old
    file back. Windows can't open folders this way, so there we skip it.
    """
    try:
        folder_handle = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(folder_handle)
    except OSError:
        pass
    finally:
        os.close(folder_handle)


def _write_text_safely(file_path: Path, text: str) -> None:
    """Write text to file_path so it is never left half-written (issue #60).

    We write to a temporary file in the same folder first, and only then
    swap it in with os.replace. os.replace swaps the whole file in one step,
    so anyone reading the file sees either the old contents or the new ones,
    never half of each, even if the server crashes in the middle.

    One difference from a plain write: if file_path is a symbolic link, the
    link is replaced by a normal file instead of writing through it.
    """
    # The temporary file must be in the same folder: os.replace can only swap
    # files in one step when they are on the same disk. Its name starts with
    # a dot and ends in .tmp (gitignored), e.g. ".users.json.k3j9.tmp".
    handle, temp_name = tempfile.mkstemp(
        dir=file_path.parent, prefix=f".{file_path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as temp_file:
            temp_file.write(text)
            temp_file.flush()
            os.fsync(temp_file.fileno())  # make sure it's really on the disk
        # mkstemp makes the file readable by its owner only. Give it the
        # permissions the old file had (or the usual ones for a new file),
        # so saving never changes who can read the data.
        try:
            mode = stat.S_IMODE(file_path.stat().st_mode)
        except FileNotFoundError:
            mode = 0o666 & ~_UMASK
        os.chmod(temp_name, mode)
        _replace_file(temp_name, file_path)
        _fsync_folder(file_path.parent)
    except BaseException:
        # Something went wrong: remove the temporary file, keep the old one.
        Path(temp_name).unlink(missing_ok=True)
        raise


class BaseRepository[T: BaseModel]:
    """Stores a list of Pydantic models in one JSON file.

    T stands for whichever model this repository holds (User, Tournament, Game).
    Every one of those models has an `id` field, which the methods below rely on.
    """

    def __init__(self, file_path: Path, model: type[T]) -> None:
        self.file_path = file_path
        self.model = model
        # Shared with every other repository for the same file (see _lock_for).
        # Methods that read, change and write the file hold it the whole time.
        self._lock = _lock_for(file_path)

    def load_all(self) -> list[T]:
        """Read the JSON file and turn each entry into a validated model.

        If the file doesn't exist yet, create it: as a copy of its example
        file next to it (users.json from users.example.json, see
        example_path), or as an empty list if there is no example (#60).

        Reading doesn't need the lock: files are only ever swapped in whole
        (see _write_text_safely), so a read never sees half a file.
        """
        try:
            text = self.file_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            with self._lock:
                # Look again now that we hold the lock: another thread may
                # have created the file (and saved something) in the meantime.
                if not self.file_path.exists():
                    _write_text_safely(self.file_path, self._starting_text())
                text = self.file_path.read_text(encoding="utf-8")
        data = json.loads(text)
        return [self.model.model_validate(item) for item in data]

    @property
    def example_path(self) -> Path:
        """The example file for this data file: users.json -> users.example.json.

        The example files are committed to Git with demo data; the real data
        files are gitignored, so accounts and password hashes you create while
        testing never end up in a commit (decided in #60).
        """
        return self.file_path.with_name(f"{self.file_path.stem}.example.json")

    def _starting_text(self) -> str:
        """What a new data file starts with: the example's contents, or "[]".

        A broken example raises ValueError *before* anything is written, so
        fixing the example is enough; no broken copy is left to delete.
        """
        try:
            text = self.example_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return "[]"
        try:
            data = json.loads(text)
        except ValueError as error:
            raise ValueError(f"{self.example_path.name} is not valid JSON: {error}") from error
        if not isinstance(data, list):
            raise ValueError(f"{self.example_path.name} must contain a JSON list")
        return text

    def save_all(self, items: list[T]) -> None:
        """Replace the file's contents with the given models."""
        # mode="json" converts values like enums into plain JSON types.
        data = [item.model_dump(mode="json") for item in items]
        with self._lock:
            _write_text_safely(self.file_path, json.dumps(data, indent=2))

    # ---------- Finding, replacing and deleting items ----------

    def get_by_id(self, item_id: str) -> T | None:
        """Return the stored item with this id, or None if there isn't one."""
        for item in self.load_all():
            if item.id == item_id:
                return item
        return None

    def get_by_id_or_raise(self, item_id: str) -> T:
        """Like get_by_id, but raise ValueError instead of returning None.

        For callers that can't go on without the item, e.g.
        TournamentService.get_tournament and record_result. The error is the same one
        _replace and _delete raise: "no tournament with id 't9'".
        """
        item = self.get_by_id(item_id)
        if item is None:
            raise self._not_found(item_id)
        return item

    def _replace(self, item: T) -> None:
        """Replace the stored item that has the same id, keeping its position.

        Raises ValueError, and changes nothing, if no stored item has that id.

        The leading underscore marks this as a helper for subclasses: a
        repository that should allow updates (tournaments, games) exposes a
        public `update` method that calls it, and one that shouldn't (users,
        for now) simply doesn't.
        """
        with self._lock:  # no other thread may change the file until we've saved
            items = self.load_all()
            for index, existing in enumerate(items):
                if existing.id == item.id:
                    items[index] = item
                    self.save_all(items)
                    return
            raise self._not_found(item.id)

    def _delete(self, item_id: str) -> None:
        """Remove the stored item with this id, permanently.

        The other items keep their order. Raises ValueError, and changes
        nothing, if no stored item has that id.

        Like _replace, this is a helper for subclasses: a repository that
        should allow deleting (only tournaments; TournamentService allows it
        only for drafts) exposes a public `delete` method that calls it.
        """
        with self._lock:
            items = self.load_all()
            remaining = [item for item in items if item.id != item_id]
            if len(remaining) == len(items):
                raise self._not_found(item_id)
            self.save_all(remaining)

    def _not_found(self, item_id: str) -> ValueError:
        """Make the error for "no stored item has this id".

        It only *makes* the error; the caller raises it, as in
        `raise self._not_found(item_id)` (get_by_id_or_raise, _replace and
        _delete all do).

        e.g. "no tournament with id 't9'" (the model's class name, lowercased).
        """
        return ValueError(f"no {self.model.__name__.lower()} with id {item_id!r}")

    # ---------- Adding new items ----------

    @staticmethod
    def _check_new_ids(existing: list[T], new_items: Iterable[T]) -> None:
        """Raise ValueError if any new item's id is already taken.

        "Taken" means used by a stored item or by another item in new_items.
        Two items with the same id would make get_by_id and update silently
        pick the first one, so duplicates are refused (decided in issue #22).
        """
        seen = {item.id for item in existing}
        for item in new_items:
            if item.id in seen:
                raise ValueError(f"id {item.id!r} is already taken")
            seen.add(item.id)

    def _add_all(self, new_items: list[T]) -> None:
        """Save new items after the stored ones, with a single write to the file.

        The shared "adding" steps (issue #52): load everything, check the new
        ids, put the new items at the end, save. add uses it for one item,
        GameRepository.add_many for a whole round. UserRepository.add keeps
        its own copy of these steps, because it also has to check the
        username between loading and saving.

        Raises ValueError, and saves nothing, if any new item's id is already
        stored or appears twice in new_items.

        Like _replace and _delete, this is a helper for subclasses. It is not
        public, so only games get an add_many: UserRepository.add also checks
        that the username is free, and a public "add many" would skip that.
        """
        with self._lock:
            items = self.load_all()
            self._check_new_ids(items, new_items)
            items.extend(new_items)
            self.save_all(items)

    def add(self, item: T) -> None:
        """Save one new item.

        Raises ValueError, and saves nothing, if an item with the same id
        already exists.
        """
        self._add_all([item])
