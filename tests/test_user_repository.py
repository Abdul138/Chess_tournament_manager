import pytest

from app.config import DATA_DIR
from app.models import User
from app.repositories.user_repository import UserRepository


def make_user(user_id, username):
    return User(id=user_id, username=username, password_hash="hashed", role="player")


def test_default_path_is_data_users_json():
    assert UserRepository().file_path == DATA_DIR / "users.json"


def test_add_saves_user(user_repo):
    user = make_user("u1", "magnus")

    user_repo.add(user)

    assert user_repo.load_all() == [user]


def test_add_keeps_existing_users(user_repo):
    first = make_user("u1", "magnus")
    second = make_user("u2", "hikaru")

    user_repo.add(first)
    user_repo.add(second)

    assert user_repo.load_all() == [first, second]


def test_get_by_id_finds_user(user_repo):
    user_repo.save_all([make_user("u1", "magnus"), make_user("u2", "hikaru")])

    assert user_repo.get_by_id("u2") == make_user("u2", "hikaru")


def test_get_by_id_missing_returns_none(user_repo):
    user_repo.save_all([make_user("u1", "magnus")])

    assert user_repo.get_by_id("nope") is None


def test_get_by_username_finds_user(user_repo):
    user_repo.save_all([make_user("u1", "magnus"), make_user("u2", "hikaru")])

    assert user_repo.get_by_username("hikaru") == make_user("u2", "hikaru")


def test_get_by_username_missing_returns_none(user_repo):
    user_repo.save_all([make_user("u1", "magnus")])

    assert user_repo.get_by_username("nope") is None


# ---------- Case-insensitive usernames (issue #22) ----------

def test_get_by_username_ignores_case_and_keeps_stored_spelling(user_repo):
    user_repo.save_all([make_user("u1", "Magnus")])

    found = user_repo.get_by_username("mAGNUS")

    assert found == make_user("u1", "Magnus")
    assert found.username == "Magnus"


# ---------- Refusing duplicates (issue #22) ----------

def test_add_refuses_duplicate_id_and_saves_nothing(user_repo):
    original = make_user("u1", "magnus")
    user_repo.add(original)

    with pytest.raises(ValueError, match="id 'u1' is already taken"):
        user_repo.add(make_user("u1", "hikaru"))

    assert user_repo.load_all() == [original]


@pytest.mark.parametrize("username", ["Magnus", "magnus", "MAGNUS"])
def test_add_refuses_taken_username_ignoring_case(user_repo, username):
    original = make_user("u1", "Magnus")
    user_repo.add(original)

    with pytest.raises(ValueError, match="username .* is already taken"):
        user_repo.add(make_user("u2", username))

    assert user_repo.load_all() == [original]


def test_add_keeps_username_capitalization(user_repo):
    user_repo.add(make_user("u1", "MagnusC"))

    assert user_repo.load_all()[0].username == "MagnusC"


def test_user_repository_has_no_public_update():
    # BaseRepository only offers a protected _replace helper. Users can't be
    # updated yet, so UserRepository must not expose an update method.
    assert not hasattr(UserRepository, "update")


# ---------- One username rule for lookup and add (issue #40) ----------
# get_by_username and add must agree on when two usernames are "the same".
# casefold() also matches letters like the German "ß" with "ss".

def test_get_by_username_uses_casefold_not_just_lower(user_repo):
    user_repo.save_all([make_user("u1", "Straße")])

    assert user_repo.get_by_username("STRASSE") == make_user("u1", "Straße")


def test_add_refuses_username_that_only_differs_by_casefold(user_repo):
    original = make_user("u1", "Straße")
    user_repo.add(original)

    with pytest.raises(ValueError, match="username 'STRASSE' is already taken"):
        user_repo.add(make_user("u2", "STRASSE"))

    assert user_repo.load_all() == [original]


@pytest.mark.parametrize(
    ("candidate", "taken_by"),
    [
        ("magnus", "u1"),
        ("MAGNUS", "u1"),
        ("Straße", "u2"),
        ("strasse", "u2"),
        ("hikaru", None),  # free: nobody has this name
    ],
)
def test_lookup_and_add_agree_on_taken_usernames(user_repo, candidate, taken_by):
    # Each row says which stored user (if any) the name belongs to, so this
    # checks both methods against the rule, not just against each other.
    user_repo.save_all([make_user("u1", "Magnus"), make_user("u2", "STRASSE")])

    found = user_repo.get_by_username(candidate)
    assert (found.id if found else None) == taken_by

    if taken_by is None:
        user_repo.add(make_user("u3", candidate))
        assert user_repo.get_by_username(candidate).id == "u3"
    else:
        with pytest.raises(ValueError, match="already taken"):
            user_repo.add(make_user("u3", candidate))


# An empty users.json (or none at all) means nobody is registered yet.
def test_get_by_username_on_empty_repository_returns_none(user_repo):
    assert user_repo.get_by_username("magnus") is None
