import json
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel


class BaseRepository[T: BaseModel]:
    """Stores a list of Pydantic models in one JSON file.

    T stands for whichever model this repository holds (User, Tournament, Game).
    Every one of those models has an `id` field, which the methods below rely on.
    """

    def __init__(self, file_path: Path, model: type[T]) -> None:
        self.file_path = file_path
        self.model = model

    def load_all(self) -> list[T]:
        """Read the JSON file and turn each entry into a validated model.

        If the file doesn't exist yet, create it as an empty list.
        """
        try:
            text = self.file_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.file_path.write_text("[]", encoding="utf-8")
            return []
        data = json.loads(text)
        return [self.model.model_validate(item) for item in data]

    def save_all(self, items: list[T]) -> None:
        """Replace the file's contents with the given models."""
        # mode="json" converts values like enums into plain JSON types.
        data = [item.model_dump(mode="json") for item in items]
        self.file_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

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
