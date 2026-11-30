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

    def add(self, item: T) -> None:
        """Save one new item.

        Raises ValueError, and saves nothing, if an item with the same id
        already exists.
        """
        items = self.load_all()
        self._check_new_ids(items, [item])
        items.append(item)
        self.save_all(items)
