import pytest

from app.config import DATA_DIR
from app.models import Game
from app.repositories.game_repository import GameRepository


def make_game(game_id, tournament_id="t1", round=1, white_id="u1", black_id="u2", result=None):
    return Game(
        id=game_id, tournament_id=tournament_id, round=round,
        white_id=white_id, black_id=black_id, result=result,
    )


def test_default_path_is_data_games_json():
    assert GameRepository().file_path == DATA_DIR / "games.json"


def test_add_saves_game(game_repo):
    game = make_game("g1")

    game_repo.add(game)

    assert game_repo.load_all() == [game]


def test_add_many_saves_all_games_after_existing_ones(game_repo):
    existing = make_game("g1")
    game_repo.add(existing)
    new = [make_game("g2", round=2), make_game("g3", round=2, white_id="u3", black_id=None, result="bye")]

    game_repo.add_many(new)

    assert game_repo.load_all() == [existing, *new]


def test_add_keeps_existing_games(game_repo):
    first = make_game("g1")
    second = make_game("g2", white_id="u3", black_id="u4")

    game_repo.add(first)
    game_repo.add(second)

    assert game_repo.load_all() == [first, second]


def test_bye_survives_round_trip(game_repo):
    bye = make_game("g1", black_id=None, result="bye")

    game_repo.add(bye)

    assert game_repo.get_by_id("g1") == bye


def test_get_by_id_finds_game(game_repo):
    game_repo.save_all([make_game("g1"), make_game("g2", white_id="u3", black_id="u4")])

    assert game_repo.get_by_id("g2") == make_game("g2", white_id="u3", black_id="u4")


def test_get_by_id_missing_returns_none(game_repo):
    game_repo.save_all([make_game("g1")])

    assert game_repo.get_by_id("nope") is None


def test_get_by_id_or_raise_finds_game(game_repo):
    game_repo.save_all([make_game("g1"), make_game("g2", white_id="u3", black_id="u4")])

    assert game_repo.get_by_id_or_raise("g2") == make_game("g2", white_id="u3", black_id="u4")


def test_get_by_id_or_raise_missing_raises(game_repo):
    game_repo.save_all([make_game("g1")])

    with pytest.raises(ValueError, match="^no game with id 'nope'$"):
        game_repo.get_by_id_or_raise("nope")


def test_list_by_tournament(game_repo):
    t1_round1 = make_game("g1", tournament_id="t1", round=1)
    t2_round1 = make_game("g2", tournament_id="t2", round=1)
    t1_round2 = make_game("g3", tournament_id="t1", round=2)
    game_repo.save_all([t1_round1, t2_round1, t1_round2])

    # Only t1's games, in saved order.
    assert game_repo.list_by_tournament("t1") == [t1_round1, t1_round2]


def test_list_by_tournament_and_round(game_repo):
    t1_round1 = make_game("g1", tournament_id="t1", round=1)
    t2_round1 = make_game("g2", tournament_id="t2", round=1)
    t1_round2 = make_game("g3", tournament_id="t1", round=2)
    game_repo.save_all([t1_round1, t2_round1, t1_round2])

    assert game_repo.list_by_tournament("t1", round=2) == [t1_round2]


def test_list_by_tournament_no_games_returns_empty_list(game_repo):
    game_repo.save_all([make_game("g1", tournament_id="t1")])

    assert game_repo.list_by_tournament("t2") == []
    assert game_repo.list_by_tournament("t1", round=5) == []


def test_update_records_result(game_repo):
    game_repo.save_all([make_game("g1"), make_game("g2", white_id="u3", black_id="u4")])
    played = make_game("g1", result="1-0")

    game_repo.update(played)

    # The played game is saved and the other one is untouched (order kept).
    assert game_repo.load_all() == [played, make_game("g2", white_id="u3", black_id="u4")]


def test_update_missing_game_raises(game_repo):
    game_repo.save_all([make_game("g1")])

    with pytest.raises(ValueError, match="^no game with id 'nope'$"):
        game_repo.update(make_game("nope"))

    # Nothing was changed.
    assert game_repo.load_all() == [make_game("g1")]


# ---------- Duplicate ids (issue #22) ----------

def test_add_refuses_duplicate_id_and_saves_nothing(game_repo):
    original = make_game("g1")
    game_repo.add(original)

    with pytest.raises(ValueError, match="already taken"):
        game_repo.add(make_game("g1", round=2))

    assert game_repo.load_all() == [original]


def test_add_many_refuses_id_already_stored_and_saves_nothing(game_repo):
    original = make_game("g1")
    game_repo.add(original)

    with pytest.raises(ValueError, match="already taken"):
        game_repo.add_many([make_game("g2"), make_game("g1", round=2)])

    assert game_repo.load_all() == [original]


def test_add_many_refuses_same_id_twice_in_one_batch(game_repo):
    with pytest.raises(ValueError, match="already taken"):
        game_repo.add_many([make_game("g1"), make_game("g1", round=2)])

    assert game_repo.load_all() == []


def test_add_and_add_many_give_the_same_exact_error(game_repo):
    # add and add_many share one rule for taken ids (issue #52), so the
    # error message is exactly the same, naming the taken id.
    game_repo.add(make_game("g1"))

    with pytest.raises(ValueError, match=r"^id 'g1' is already taken$"):
        game_repo.add(make_game("g1", round=2))
    with pytest.raises(ValueError, match=r"^id 'g1' is already taken$"):
        game_repo.add_many([make_game("g1", round=2)])


def test_add_many_writes_the_file_only_once(game_repo, monkeypatch):
    # Pairing a round saves all its games in one call to save_all, rather
    # than one call per game. (The write itself is not crash-proof: that is
    # a separate question about save_all.)
    game_repo.add(make_game("g1"))
    calls = []
    original_save_all = game_repo.save_all

    def counting_save_all(items):
        calls.append(items)
        original_save_all(items)

    monkeypatch.setattr(game_repo, "save_all", counting_save_all)

    game_repo.add_many([make_game("g2"), make_game("g3", round=2)])

    assert len(calls) == 1
    assert [game.id for game in game_repo.load_all()] == ["g1", "g2", "g3"]


def test_add_many_with_no_games_keeps_existing_games(game_repo):
    game_repo.add(make_game("g1"))

    game_repo.add_many([])

    assert game_repo.load_all() == [make_game("g1")]
