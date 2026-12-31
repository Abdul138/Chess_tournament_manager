import pytest

from app.models import TournamentStatus, User
from app.repositories.game_repository import GameRepository
from app.repositories.tournament_repository import TournamentRepository
from app.repositories.user_repository import UserRepository
from app.services.pairing import NoValidPairingError, round_robin_pairings
from app.services.tournament_service import TournamentService, max_swiss_rounds


# ---------- Helpers ----------
# Every helper that builds a tournament for the tests lives here, so there is
# one place to look and no two helpers do the same job.
#
# One helper per status (each takes just the service, so they can be passed
# to @pytest.mark.parametrize("make", [...])):
#     create_round_robin   -> draft
#     open_tournament      -> registration_open
#     started_tournament   -> in_progress (2 players, round 1, not paired)
#     finished_tournament  -> finished
#     cancelled_tournament -> cancelled (cancelled while still a draft)
#
# The others: open_with_players / started_with_players / paired_round_one build
# a round robin with chosen players, and complete_current_round /
# play_all_rounds play its rounds.
#
# Swiss: open_swiss builds one with registration open, and the rest build on
# it: started_swiss (started), open_swiss_with_players (players u1, u2, ...
# all rated 1000), and swiss_played_with_more_rounds /
# swiss_stuck_after_round_three (rounds already played, for finishing early).

def create_round_robin(service, max_players=4):
    return service.create_tournament(
        name="Club RR", organizer_id="o1", format="round_robin", max_players=max_players,
    )


def open_tournament(service, max_players=4):
    """Create a round robin and open its registration."""
    tournament = create_round_robin(service, max_players)
    return service.open_registration(tournament.id)


def open_with_players(service, player_ids, max_players=4):
    tournament = open_tournament(service, max_players)
    for player_id in player_ids:
        service.register_player(tournament.id, player_id)
    return service.get_tournament(tournament.id)


def started_with_players(service, player_ids, max_players=4):
    """Create a round robin, register the players and start it."""
    tournament = open_with_players(service, player_ids, max_players)
    return service.start_tournament(tournament.id)


def paired_round_one(service, player_ids=("u1", "u2", "u3", "u4")):
    """Start a round robin with these players and pair round 1.

    Returns the tournament and its round 1 games.
    """
    tournament = started_with_players(service, list(player_ids))
    games = service.pair_current_round(tournament.id)
    return tournament, games


def complete_current_round(service, tournament_id, result="1-0"):
    """Pair the current round and enter the same result for every game (byes keep "bye")."""
    for game in service.pair_current_round(tournament_id):
        if game.result is None:
            service.record_result(game.id, result)


def play_all_rounds(service, tournament):
    """Pair, score and advance through every round, stopping on the last one."""
    for round_number in range(1, tournament.total_rounds + 1):
        complete_current_round(service, tournament.id)
        if round_number < tournament.total_rounds:
            service.advance_round(tournament.id)


def started_tournament(service):
    """A 2-player round robin that has started (round 1, not paired yet)."""
    return started_with_players(service, ["u1", "u2"])


def finished_tournament(service):
    """A 2-player round robin played to the end: its one game is a 1-0 win for white."""
    tournament = started_tournament(service)
    complete_current_round(service, tournament.id)
    return service.finish_tournament(tournament.id)


def cancelled_tournament(service):
    """A round robin cancelled while it was still a draft."""
    tournament = create_round_robin(service)
    return service.cancel_tournament(tournament.id)


def open_swiss(service, user_repo, ratings, *, num_rounds, max_players=None):
    """Save a user for each rating, then create a Swiss and register them all.

    ratings maps player id to rating; players register in that order.
    max_players defaults to exactly the number of players. num_rounds and
    max_players must be given by name, so they can't be swapped by mistake.
    Returns the tournament with registration still open.
    """
    if max_players is None:
        max_players = len(ratings)
    for player_id, rating in ratings.items():
        user_repo.add(User(id=player_id, username=player_id, password_hash="x",
                           role="player", rating=rating))
    tournament = service.create_tournament(
        name="Club Swiss", organizer_id="o1", format="swiss",
        max_players=max_players, num_rounds=num_rounds,
    )
    service.open_registration(tournament.id)
    for player_id in ratings:
        service.register_player(tournament.id, player_id)
    return service.get_tournament(tournament.id)


def started_swiss(service, user_repo, ratings, num_rounds=None):
    """Like open_swiss, then start the tournament.

    num_rounds defaults to the most the rules allow (half the players, #35).
    """
    if num_rounds is None:
        num_rounds = max_swiss_rounds(len(ratings))
    tournament = open_swiss(service, user_repo, ratings, num_rounds=num_rounds)
    return service.start_tournament(tournament.id)


def open_swiss_with_players(service, user_repo, player_count, max_players, num_rounds):
    """A Swiss with registration open and players u1, u2, ... (all rated 1000) registered."""
    ratings = {f"u{n}": 1000 for n in range(1, player_count + 1)}
    return open_swiss(service, user_repo, ratings, num_rounds=num_rounds, max_players=max_players)


# 6 players who draw every game get stuck in round 4: no pairing is left
# without a rematch. The round limit (#35) stops anyone creating 4 rounds
# for 6 players today, so these helpers raise num_rounds directly in
# storage, like a tournament saved before the limit existed.

SIX_PLAYERS = {f"u{n}": 2000 - 10 * n for n in range(1, 7)}


def swiss_played_with_more_rounds(service, user_repo, ratings, num_rounds, played, result):
    """A Swiss with num_rounds raised in storage, and its first `played` rounds all ending in result."""
    tournament = started_swiss(service, user_repo, ratings)
    stored = service.get_tournament(tournament.id)
    stored.num_rounds = num_rounds
    service.repository.update(stored)
    for round_number in range(1, played + 1):
        complete_current_round(service, tournament.id, result)
        if round_number < played:
            service.advance_round(tournament.id)
    return service.get_tournament(tournament.id)


def swiss_stuck_after_round_three(service, user_repo, num_rounds=4):
    """A 6-player Swiss with rounds 1-3 all drawn (round 3 is current); round 4 can't be paired."""
    return swiss_played_with_more_rounds(service, user_repo, SIX_PLAYERS, num_rounds, 3, "1/2-1/2")


# ---------- Setup ----------

def test_default_repository_uses_real_data_folder():
    assert TournamentService().repository.file_path == TournamentRepository().file_path


def test_default_game_repository_uses_real_data_folder():
    assert TournamentService().game_repository.file_path == GameRepository().file_path


def test_default_user_repository_uses_real_data_folder():
    assert TournamentService().user_repository.file_path == UserRepository().file_path


# ---------- create_tournament ----------

def test_create_saves_a_draft(tournament_service, tournament_repo):
    tournament = create_round_robin(tournament_service)

    assert tournament.status == TournamentStatus.DRAFT
    assert tournament.player_ids == []
    assert tournament.current_round == 0
    assert tournament_repo.get_by_id(tournament.id) == tournament


def test_create_swiss_keeps_num_rounds(tournament_service):
    tournament = tournament_service.create_tournament(
        name="Open", organizer_id="o1", format="swiss", max_players=16, num_rounds=5,
    )

    assert tournament.num_rounds == 5


def test_create_gives_each_tournament_a_different_id(tournament_service):
    first = create_round_robin(tournament_service)
    second = create_round_robin(tournament_service)

    assert first.id != second.id
    assert len(first.id) == 32  # uuid4().hex is 32 hex characters


def test_create_with_invalid_details_raises_and_saves_nothing(tournament_service, tournament_repo):
    # Swiss without num_rounds is rejected by the Tournament model.
    with pytest.raises(ValueError):
        tournament_service.create_tournament(
            name="Open", organizer_id="o1", format="swiss", max_players=16,
        )

    assert tournament_repo.load_all() == []


def test_create_with_unknown_format_raises_and_saves_nothing(tournament_service, tournament_repo):
    # Only "round_robin" and "swiss" exist (issue #56); the Tournament model rejects anything else.
    with pytest.raises(ValueError, match="round_robin"):
        tournament_service.create_tournament(
            name="Open", organizer_id="o1", format="knockout", max_players=8, num_rounds=3,
        )

    assert tournament_repo.load_all() == []


# ---------- get_tournament ----------

def test_get_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="^no tournament with id 'missing'$"):
        tournament_service.get_tournament("missing")


# ---------- Wrong-status error message (shared by seven actions) ----------
# Each action below needs the tournament to be in one particular status. These
# tests call it on a finished tournament (which suits none of them) and check
# the whole error message, word for word, so the wording can't change by
# accident (e.g. during a refactor).

@pytest.mark.parametrize(
    "call, action, expected_status",
    [
        (lambda s, t: s.open_registration(t), "open registration", "draft"),
        (lambda s, t: s.register_player(t, "u3"), "register", "registration_open"),
        (lambda s, t: s.withdraw_player(t, "u1"), "withdraw", "registration_open"),
        (lambda s, t: s.start_tournament(t), "start", "registration_open"),
        (lambda s, t: s.pair_current_round(t), "pair round", "in_progress"),
        (lambda s, t: s.advance_round(t), "advance round", "in_progress"),
        (lambda s, t: s.finish_tournament(t), "finish", "in_progress"),
    ],
)
def test_wrong_status_error_message(tournament_service, call, action, expected_status):
    tournament = finished_tournament(tournament_service)
    message = f"cannot {action}: tournament is 'finished', it must be '{expected_status}'"

    with pytest.raises(ValueError) as error:
        call(tournament_service, tournament.id)

    assert str(error.value) == message


# ---------- open_registration ----------

def test_open_registration_moves_draft_to_registration_open(tournament_service, tournament_repo):
    tournament = create_round_robin(tournament_service)

    opened = tournament_service.open_registration(tournament.id)

    assert opened.status == TournamentStatus.REGISTRATION_OPEN
    assert tournament_repo.get_by_id(tournament.id).status == TournamentStatus.REGISTRATION_OPEN


def test_open_registration_twice_raises(tournament_service):
    tournament = open_tournament(tournament_service)

    with pytest.raises(ValueError, match="cannot open registration"):
        tournament_service.open_registration(tournament.id)


def test_open_registration_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.open_registration("missing")


# ---------- register_player ----------

def test_register_adds_player_and_saves(tournament_service, tournament_repo):
    tournament = open_tournament(tournament_service)

    updated = tournament_service.register_player(tournament.id, "u1")

    assert updated.player_ids == ["u1"]
    assert tournament_repo.get_by_id(tournament.id).player_ids == ["u1"]


def test_register_keeps_registration_order(tournament_service):
    tournament = open_with_players(tournament_service, ["u2", "u1", "u3"])

    assert tournament.player_ids == ["u2", "u1", "u3"]


def test_register_while_draft_raises(tournament_service):
    tournament = create_round_robin(tournament_service)

    with pytest.raises(ValueError, match="cannot register"):
        tournament_service.register_player(tournament.id, "u1")


def test_register_after_start_raises(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.start_tournament(tournament.id)

    with pytest.raises(ValueError, match="cannot register"):
        tournament_service.register_player(tournament.id, "u3")


def test_register_same_player_twice_raises(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1"])

    with pytest.raises(ValueError, match="already registered"):
        tournament_service.register_player(tournament.id, "u1")

    assert tournament_repo.get_by_id(tournament.id).player_ids == ["u1"]


def test_register_when_full_raises(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2"], max_players=2)

    with pytest.raises(ValueError, match="full"):
        tournament_service.register_player(tournament.id, "u3")

    assert tournament_repo.get_by_id(tournament.id).player_ids == ["u1", "u2"]


def test_withdrawn_players_do_not_count_towards_max_players(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"], max_players=2)
    tournament_service.withdraw_player(tournament.id, "u2")

    updated = tournament_service.register_player(tournament.id, "u3")

    assert updated.player_ids == ["u1", "u2", "u3"]
    assert updated.active_player_ids == ["u1", "u3"]


def test_withdrawn_player_can_register_again(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.withdraw_player(tournament.id, "u1")

    updated = tournament_service.register_player(tournament.id, "u1")

    # Taken out of withdrawn_ids, and not added to player_ids a second time.
    assert updated.player_ids == ["u1", "u2"]
    assert updated.withdrawn_ids == []
    assert tournament_repo.get_by_id(tournament.id) == updated


def test_returning_player_keeps_their_original_place(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.withdraw_player(tournament.id, "u1")
    tournament_service.register_player(tournament.id, "u3")

    updated = tournament_service.register_player(tournament.id, "u1")

    # u1 comes back in their first spot, not after u3.
    assert updated.active_player_ids == ["u1", "u2", "u3"]


def test_withdraw_register_withdraw_again(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.withdraw_player(tournament.id, "u1")
    tournament_service.register_player(tournament.id, "u1")

    updated = tournament_service.withdraw_player(tournament.id, "u1")

    assert updated.player_ids == ["u1", "u2"]
    assert updated.withdrawn_ids == ["u1"]


def test_withdrawn_player_registering_again_when_full_raises(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2"], max_players=2)
    tournament_service.withdraw_player(tournament.id, "u1")
    tournament_service.register_player(tournament.id, "u3")

    with pytest.raises(ValueError, match="full"):
        tournament_service.register_player(tournament.id, "u1")

    assert tournament_repo.get_by_id(tournament.id).withdrawn_ids == ["u1"]


def test_register_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.register_player("missing", "u1")


# ---------- withdraw_player ----------

def test_withdraw_keeps_player_id_and_adds_to_withdrawn(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2", "u3"])

    updated = tournament_service.withdraw_player(tournament.id, "u2")

    assert updated.player_ids == ["u1", "u2", "u3"]
    assert updated.withdrawn_ids == ["u2"]
    assert updated.active_player_ids == ["u1", "u3"]
    assert tournament_repo.get_by_id(tournament.id) == updated


def test_withdraw_while_draft_raises(tournament_service):
    tournament = create_round_robin(tournament_service)

    with pytest.raises(ValueError, match="cannot withdraw"):
        tournament_service.withdraw_player(tournament.id, "u1")


def test_withdraw_after_start_raises(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2", "u3"])
    tournament_service.start_tournament(tournament.id)

    with pytest.raises(ValueError, match="cannot withdraw"):
        tournament_service.withdraw_player(tournament.id, "u3")

    assert tournament_repo.get_by_id(tournament.id).withdrawn_ids == []


def test_withdraw_unregistered_player_raises(tournament_service):
    tournament = open_with_players(tournament_service, ["u1"])

    with pytest.raises(ValueError, match="not registered"):
        tournament_service.withdraw_player(tournament.id, "u9")


def test_withdraw_twice_raises(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.withdraw_player(tournament.id, "u1")

    with pytest.raises(ValueError, match="already withdrawn"):
        tournament_service.withdraw_player(tournament.id, "u1")

    assert tournament_repo.get_by_id(tournament.id).withdrawn_ids == ["u1"]


def test_withdraw_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.withdraw_player("missing", "u1")


# ---------- start_tournament ----------

def test_start_moves_to_in_progress_at_round_one(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2"])

    started = tournament_service.start_tournament(tournament.id)

    assert started.status == TournamentStatus.IN_PROGRESS
    assert started.current_round == 1
    saved = tournament_repo.get_by_id(tournament.id)
    assert saved.status == TournamentStatus.IN_PROGRESS
    assert saved.current_round == 1


@pytest.mark.parametrize("player_ids", [[], ["u1"]])
def test_start_with_fewer_than_two_players_raises(tournament_service, tournament_repo, player_ids):
    tournament = open_with_players(tournament_service, player_ids)

    with pytest.raises(ValueError, match="at least 2 players"):
        tournament_service.start_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).status == TournamentStatus.REGISTRATION_OPEN


def test_start_counts_only_active_players(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.withdraw_player(tournament.id, "u2")

    with pytest.raises(ValueError, match="at least 2 players"):
        tournament_service.start_tournament(tournament.id)


def test_start_while_draft_raises(tournament_service):
    tournament = create_round_robin(tournament_service)

    with pytest.raises(ValueError, match="cannot start"):
        tournament_service.start_tournament(tournament.id)


def test_start_twice_raises(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.start_tournament(tournament.id)

    with pytest.raises(ValueError, match="cannot start"):
        tournament_service.start_tournament(tournament.id)


def test_start_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.start_tournament("missing")


# ---------- pair_current_round ----------

def test_pair_round_one_saves_one_game_per_pair(tournament_service, game_repo):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])

    games = tournament_service.pair_current_round(tournament.id)

    assert len(games) == 2
    assert game_repo.list_by_tournament(tournament.id, round=1) == games
    for game in games:
        assert game.tournament_id == tournament.id
        assert game.round == 1
        assert game.result is None  # not played yet
    # Every player is in exactly one game.
    seated = [player for game in games for player in (game.white_id, game.black_id)]
    assert sorted(seated) == ["u1", "u2", "u3", "u4"]


def test_pair_uses_round_robin_pairings(tournament_service):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])

    games = tournament_service.pair_current_round(tournament.id)

    assert [(g.white_id, g.black_id) for g in games] == round_robin_pairings(
        ["u1", "u2", "u3", "u4"], 1
    )


def test_pair_odd_count_saves_a_bye(tournament_service, game_repo):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3"])

    games = tournament_service.pair_current_round(tournament.id)

    byes = [game for game in game_repo.list_by_tournament(tournament.id) if game.black_id is None]
    assert len(games) == 2
    assert len(byes) == 1
    assert byes[0].result == "bye"
    # Every player appears exactly once: two in the game, one with the bye.
    seated = [p for game in games for p in (game.white_id, game.black_id) if p is not None]
    assert sorted(seated) == ["u1", "u2", "u3"]


def test_pair_leaves_out_withdrawn_players(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2", "u3"])
    tournament_service.withdraw_player(tournament.id, "u3")
    tournament_service.start_tournament(tournament.id)

    games = tournament_service.pair_current_round(tournament.id)

    assert [(g.white_id, g.black_id) for g in games] == [("u1", "u2")]


def test_pair_gives_each_game_a_different_id(tournament_service):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])

    games = tournament_service.pair_current_round(tournament.id)

    assert len({game.id for game in games}) == len(games)
    assert all(len(game.id) == 32 for game in games)  # uuid4().hex


def test_pair_same_round_twice_raises(tournament_service, game_repo):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])
    first = tournament_service.pair_current_round(tournament.id)

    with pytest.raises(ValueError, match="already been paired"):
        tournament_service.pair_current_round(tournament.id)

    assert game_repo.list_by_tournament(tournament.id) == first


def test_pair_next_round_after_round_one(tournament_service, game_repo):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])
    for game in tournament_service.pair_current_round(tournament.id):
        tournament_service.record_result(game.id, "1-0")
    tournament_service.advance_round(tournament.id)

    games = tournament_service.pair_current_round(tournament.id)

    assert {game.round for game in games} == {2}
    assert len(game_repo.list_by_tournament(tournament.id)) == 4


def test_pair_only_touches_its_own_tournament(tournament_service, game_repo):
    first = started_with_players(tournament_service, ["u1", "u2"])
    second = started_with_players(tournament_service, ["u3", "u4"])
    tournament_service.pair_current_round(first.id)

    # The other tournament's round 1 is still unpaired, so this works.
    games = tournament_service.pair_current_round(second.id)

    assert {game.tournament_id for game in games} == {second.id}
    assert len(game_repo.load_all()) == 2


@pytest.mark.parametrize("make", [create_round_robin, open_tournament])
def test_pair_before_start_raises(tournament_service, game_repo, make):
    tournament = make(tournament_service)

    with pytest.raises(ValueError, match="cannot pair round"):
        tournament_service.pair_current_round(tournament.id)

    assert game_repo.load_all() == []


def test_pair_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.pair_current_round("missing")


# ---------- record_result ----------

@pytest.mark.parametrize("result", ["1-0", "0-1", "1/2-1/2"])
def test_record_result_saves_the_result(tournament_service, game_repo, result):
    _, games = paired_round_one(tournament_service)
    game = games[0]

    updated = tournament_service.record_result(game.id, result)

    assert updated.result == result
    assert game_repo.get_by_id(game.id) == updated


def test_record_result_keeps_the_rest_of_the_game(tournament_service, game_repo):
    _, games = paired_round_one(tournament_service)
    game = games[0]

    tournament_service.record_result(game.id, "1-0")

    stored = game_repo.get_by_id(game.id)
    assert stored.model_copy(update={"result": None}) == game


def test_record_result_only_changes_that_game(tournament_service, game_repo):
    _, games = paired_round_one(tournament_service)

    tournament_service.record_result(games[0].id, "1-0")

    assert game_repo.get_by_id(games[1].id).result is None


def test_record_result_twice_replaces_the_old_result(tournament_service, game_repo):
    # Decided in #17: a wrong result can be corrected.
    _, games = paired_round_one(tournament_service)
    game = games[0]
    tournament_service.record_result(game.id, "1-0")

    tournament_service.record_result(game.id, "1/2-1/2")

    assert game_repo.get_by_id(game.id).result == "1/2-1/2"
    assert len(game_repo.load_all()) == len(games)


def test_record_result_for_an_earlier_round(tournament_service, game_repo):
    # Decided in #17: earlier rounds can still get (or correct) results.
    tournament, round_one = paired_round_one(tournament_service)
    for game in round_one:
        tournament_service.record_result(game.id, "1-0")
    tournament_service.advance_round(tournament.id)
    tournament_service.pair_current_round(tournament.id)

    tournament_service.record_result(round_one[0].id, "0-1")

    assert game_repo.get_by_id(round_one[0].id).result == "0-1"


@pytest.mark.parametrize("result", ["bye", None, "1-1", "", "draw"])
def test_record_invalid_result_raises(tournament_service, game_repo, result):
    _, games = paired_round_one(tournament_service)

    with pytest.raises(ValueError) as error:
        tournament_service.record_result(games[0].id, result)

    # The exact message, so moving the list of results elsewhere (#54) can't change it.
    assert str(error.value) == f"invalid result {result!r}: it must be one of 1-0, 0-1, 1/2-1/2"

    assert game_repo.get_by_id(games[0].id).result is None


def test_record_result_for_a_bye_raises(tournament_service, game_repo):
    _, games = paired_round_one(tournament_service, ("u1", "u2", "u3"))
    bye = next(game for game in games if game.black_id is None)

    with pytest.raises(ValueError, match="bye"):
        tournament_service.record_result(bye.id, "1-0")

    assert game_repo.get_by_id(bye.id).result == "bye"


def test_record_result_unknown_game_raises(tournament_service):
    with pytest.raises(ValueError, match="^no game with id 'missing'$"):
        tournament_service.record_result("missing", "1-0")


@pytest.mark.parametrize("status", [TournamentStatus.FINISHED, TournamentStatus.CANCELLED])
def test_record_result_when_not_in_progress_raises(
    tournament_service, tournament_repo, game_repo, status
):
    tournament, games = paired_round_one(tournament_service)
    # Set the status directly so both cases are tested the same way.
    stored = tournament_repo.get_by_id(tournament.id)
    stored.status = status
    tournament_repo.update(stored)

    with pytest.raises(ValueError, match="cannot record result"):
        tournament_service.record_result(games[0].id, "1-0")

    assert game_repo.get_by_id(games[0].id).result is None


# ---------- advance_round ----------

def test_advance_round_moves_to_the_next_round(tournament_service, tournament_repo):
    tournament, games = paired_round_one(tournament_service)
    for game in games:
        tournament_service.record_result(game.id, "1/2-1/2")

    advanced = tournament_service.advance_round(tournament.id)

    assert advanced.current_round == 2
    assert advanced.status == TournamentStatus.IN_PROGRESS
    assert tournament_repo.get_by_id(tournament.id) == advanced


def test_advance_round_does_not_pair_the_next_round(tournament_service, game_repo):
    # Decided in #18: pairing stays a separate step.
    tournament, games = paired_round_one(tournament_service)
    for game in games:
        tournament_service.record_result(game.id, "1-0")

    tournament_service.advance_round(tournament.id)

    assert game_repo.list_by_tournament(tournament.id, round=2) == []


def test_advance_round_counts_a_bye_as_complete(tournament_service):
    # Three players: one game and one bye each round.
    tournament, games = paired_round_one(tournament_service, ("u1", "u2", "u3"))
    for game in games:
        if game.result is None:
            tournament_service.record_result(game.id, "0-1")

    assert tournament_service.advance_round(tournament.id).current_round == 2


def test_recording_the_last_result_does_not_advance(tournament_service, tournament_repo):
    # Decided in #18: only the organizer advances the round.
    tournament, games = paired_round_one(tournament_service)
    for game in games:
        tournament_service.record_result(game.id, "1-0")

    assert tournament_repo.get_by_id(tournament.id).current_round == 1


def test_advance_round_before_pairing_raises(tournament_service, tournament_repo):
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])

    with pytest.raises(ValueError, match="round 1 has not been paired"):
        tournament_service.advance_round(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).current_round == 1


def test_advance_round_with_missing_results_raises(tournament_service, tournament_repo):
    tournament, games = paired_round_one(tournament_service)
    tournament_service.record_result(games[0].id, "1-0")  # games[1] has no result

    with pytest.raises(ValueError, match=r"1 game\(s\) in round 1 have no result"):
        tournament_service.advance_round(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).current_round == 1


def test_advance_past_the_last_round_raises(tournament_service, tournament_repo):
    # Two players: a round robin with only one round.
    tournament = started_tournament(tournament_service)
    complete_current_round(tournament_service, tournament.id)

    with pytest.raises(ValueError, match="last round, use finish_tournament"):
        tournament_service.advance_round(tournament.id)

    stored = tournament_repo.get_by_id(tournament.id)
    assert stored.current_round == 1
    assert stored.status == TournamentStatus.IN_PROGRESS


@pytest.mark.parametrize("make", [create_round_robin, open_tournament])
def test_advance_round_before_start_raises(tournament_service, make):
    tournament = make(tournament_service)

    with pytest.raises(ValueError, match="cannot advance round"):
        tournament_service.advance_round(tournament.id)


def test_advance_round_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.advance_round("missing")


# ---------- finish_tournament ----------

def test_play_a_whole_round_robin_and_finish(tournament_service, tournament_repo, game_repo):
    # Four players: 3 rounds, 2 games each.
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3", "u4"])
    play_all_rounds(tournament_service, tournament)

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 3
    assert tournament_repo.get_by_id(tournament.id) == finished
    assert len(game_repo.list_by_tournament(tournament.id)) == 6


def test_finish_with_an_odd_number_of_players(tournament_service):
    # Three players: 3 rounds, each with one game and one bye.
    tournament = started_with_players(tournament_service, ["u1", "u2", "u3"])
    play_all_rounds(tournament_service, tournament)

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 3


def test_finish_before_the_last_round_raises(tournament_service, tournament_repo):
    tournament, games = paired_round_one(tournament_service)
    for game in games:
        tournament_service.record_result(game.id, "1-0")

    with pytest.raises(ValueError, match="round 1 of 3 is not the last round"):
        tournament_service.finish_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).status == TournamentStatus.IN_PROGRESS


def test_finish_before_the_last_round_is_paired_raises(tournament_service, tournament_repo):
    tournament = started_tournament(tournament_service)  # 2 players: only one round

    with pytest.raises(ValueError, match="has not been paired"):
        tournament_service.finish_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).status == TournamentStatus.IN_PROGRESS


def test_finish_with_missing_results_raises(tournament_service, tournament_repo):
    tournament = started_tournament(tournament_service)  # 2 players: only one round
    tournament_service.pair_current_round(tournament.id)

    with pytest.raises(ValueError, match="have no result yet"):
        tournament_service.finish_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).status == TournamentStatus.IN_PROGRESS


def test_finish_twice_raises(tournament_service):
    tournament = finished_tournament(tournament_service)

    with pytest.raises(ValueError, match="cannot finish"):
        tournament_service.finish_tournament(tournament.id)


def test_no_actions_after_finishing(tournament_service):
    tournament = finished_tournament(tournament_service)

    with pytest.raises(ValueError, match="cannot advance round"):
        tournament_service.advance_round(tournament.id)
    with pytest.raises(ValueError, match="cannot pair round"):
        tournament_service.pair_current_round(tournament.id)


def test_record_result_after_finishing_raises(tournament_service, game_repo):
    tournament = finished_tournament(tournament_service)  # its one game ended 1-0
    game = game_repo.list_by_tournament(tournament.id)[0]

    with pytest.raises(ValueError, match="cannot record result"):
        tournament_service.record_result(game.id, "0-1")

    assert game_repo.get_by_id(game.id).result == "1-0"


def test_advance_on_the_last_round_with_missing_results_points_to_finish(tournament_service):
    # Both actions check "is this the last round?" before "is the round complete?".
    tournament = started_tournament(tournament_service)  # 2 players: only one round
    tournament_service.pair_current_round(tournament.id)

    with pytest.raises(ValueError, match="use finish_tournament"):
        tournament_service.advance_round(tournament.id)


@pytest.mark.parametrize("make", [create_round_robin, open_tournament])
def test_finish_before_start_raises(tournament_service, make):
    tournament = make(tournament_service)

    with pytest.raises(ValueError, match="cannot finish"):
        tournament_service.finish_tournament(tournament.id)


def test_finish_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.finish_tournament("missing")


# ---------- cancel_tournament ----------

@pytest.mark.parametrize("make", [create_round_robin, open_tournament, started_tournament])
def test_cancel_from_each_allowed_status(tournament_service, tournament_repo, make):
    # Decided in #19: draft, registration_open and in_progress can all be cancelled.
    tournament = make(tournament_service)

    cancelled = tournament_service.cancel_tournament(tournament.id)

    assert cancelled.status == TournamentStatus.CANCELLED
    assert tournament_repo.get_by_id(tournament.id) == cancelled


def test_cancel_keeps_the_players(tournament_service, tournament_repo):
    tournament = open_with_players(tournament_service, ["u1", "u2"])

    tournament_service.cancel_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).player_ids == ["u1", "u2"]


def test_cancel_in_progress_keeps_the_games(tournament_service, tournament_repo, game_repo):
    # Decided in #19: games stay as a record of what happened.
    tournament, games = paired_round_one(tournament_service)
    tournament_service.record_result(games[0].id, "1-0")

    tournament_service.cancel_tournament(tournament.id)

    stored = tournament_repo.get_by_id(tournament.id)
    assert stored.status == TournamentStatus.CANCELLED
    assert stored.current_round == 1
    assert game_repo.list_by_tournament(tournament.id) == [
        games[0].model_copy(update={"result": "1-0"}),
        games[1],
    ]


def test_cancel_only_changes_that_tournament(tournament_service, tournament_repo):
    first = open_tournament(tournament_service)
    second = open_tournament(tournament_service)

    tournament_service.cancel_tournament(first.id)

    assert tournament_repo.get_by_id(second.id).status == TournamentStatus.REGISTRATION_OPEN


def test_cancel_twice_raises(tournament_service):
    tournament = cancelled_tournament(tournament_service)

    with pytest.raises(ValueError, match="already 'cancelled'"):
        tournament_service.cancel_tournament(tournament.id)


def test_cancel_finished_raises(tournament_service, tournament_repo):
    tournament = finished_tournament(tournament_service)

    with pytest.raises(ValueError, match="already 'finished'"):
        tournament_service.cancel_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id).status == TournamentStatus.FINISHED


def test_cancel_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.cancel_tournament("missing")


def test_cancelled_draft_cannot_be_reopened(tournament_service):
    # Decided in #19: cancelling is final.
    tournament = cancelled_tournament(tournament_service)

    with pytest.raises(ValueError, match="cannot open registration"):
        tournament_service.open_registration(tournament.id)


def test_no_registration_actions_after_cancelling(tournament_service):
    tournament = open_with_players(tournament_service, ["u1", "u2"])
    tournament_service.cancel_tournament(tournament.id)

    with pytest.raises(ValueError, match="cannot register"):
        tournament_service.register_player(tournament.id, "u3")
    with pytest.raises(ValueError, match="cannot withdraw"):
        tournament_service.withdraw_player(tournament.id, "u1")
    with pytest.raises(ValueError, match="cannot start"):
        tournament_service.start_tournament(tournament.id)


def test_no_round_actions_after_cancelling(tournament_service, game_repo):
    tournament, games = paired_round_one(tournament_service)
    tournament_service.cancel_tournament(tournament.id)

    with pytest.raises(ValueError, match="cannot record result"):
        tournament_service.record_result(games[0].id, "1-0")
    with pytest.raises(ValueError, match="cannot advance round"):
        tournament_service.advance_round(tournament.id)
    with pytest.raises(ValueError, match="cannot finish"):
        tournament_service.finish_tournament(tournament.id)
    with pytest.raises(ValueError, match="cannot pair round"):
        tournament_service.pair_current_round(tournament.id)
    assert game_repo.get_by_id(games[0].id).result is None


# ---------- delete_tournament ----------

def test_delete_draft_removes_it(tournament_service, tournament_repo):
    # Decided in #19: a draft made by mistake can be deleted permanently.
    draft = create_round_robin(tournament_service)
    other = create_round_robin(tournament_service)

    tournament_service.delete_tournament(draft.id)

    assert tournament_repo.get_by_id(draft.id) is None
    assert tournament_repo.load_all() == [other]


@pytest.mark.parametrize(
    "make", [open_tournament, started_tournament, finished_tournament, cancelled_tournament]
)
def test_delete_non_draft_raises_and_keeps_it(tournament_service, tournament_repo, make):
    # Decided in #19: once registration opens, cancel instead of deleting.
    tournament = make(tournament_service)

    with pytest.raises(ValueError, match="only drafts can be deleted"):
        tournament_service.delete_tournament(tournament.id)

    assert tournament_repo.get_by_id(tournament.id) == tournament


def test_delete_unknown_tournament_raises(tournament_service):
    with pytest.raises(ValueError, match="no tournament"):
        tournament_service.delete_tournament("missing")


# ---------- Swiss tournaments (issue #29) ----------

def test_swiss_round_one_pairs_top_half_against_bottom_half(tournament_service, user_repo, game_repo):
    ratings = {"u1": 1500, "u2": 1800, "u3": 1200, "u4": 2000}  # ranked u4, u2, u1, u3
    tournament = started_swiss(tournament_service, user_repo, ratings)

    games = tournament_service.pair_current_round(tournament.id)

    # Board 1: u4 v u1 (higher-ranked white); board 2: u2 v u3 (higher-ranked black).
    assert [(g.white_id, g.black_id) for g in games] == [("u4", "u1"), ("u3", "u2")]
    assert all(g.round == 1 and g.result is None for g in games)
    assert game_repo.list_by_tournament(tournament.id) == games


def test_swiss_odd_count_saves_a_bye(tournament_service, user_repo):
    ratings = {"u1": 1500, "u2": 1400, "u3": 1300}
    tournament = started_swiss(tournament_service, user_repo, ratings)

    games = tournament_service.pair_current_round(tournament.id)

    bye = games[-1]
    assert (bye.white_id, bye.black_id, bye.result) == ("u3", None, "bye")


def test_swiss_round_two_uses_round_one_results(tournament_service, user_repo):
    ratings = {"u1": 2000, "u2": 1900, "u3": 1800, "u4": 1700}
    tournament = started_swiss(tournament_service, user_repo, ratings)
    for game in tournament_service.pair_current_round(tournament.id):
        # Round 1 is u1 v u3 and u2 v u4: let the lower-rated players win.
        lower_rated_won = "0-1" if ratings[game.white_id] > ratings[game.black_id] else "1-0"
        tournament_service.record_result(game.id, lower_rated_won)
    tournament_service.advance_round(tournament.id)

    games = tournament_service.pair_current_round(tournament.id)

    # Winners (u3, u4) meet, and losers (u1, u2) meet.
    assert {frozenset((g.white_id, g.black_id)) for g in games} == {
        frozenset(("u3", "u4")), frozenset(("u1", "u2")),
    }
    assert all(g.round == 2 for g in games)


def test_swiss_full_tournament_can_be_finished(tournament_service, user_repo, game_repo):
    ratings = {f"u{n}": 1000 + 10 * n for n in range(1, 8)}  # 7 players, 3 rounds
    tournament = started_swiss(tournament_service, user_repo, ratings, num_rounds=3)

    play_all_rounds(tournament_service, tournament)
    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    games = game_repo.list_by_tournament(tournament.id)
    pairs = [frozenset((g.white_id, g.black_id)) for g in games if g.black_id is not None]
    assert len(pairs) == len(set(pairs))  # no rematches
    byes = [g.white_id for g in games if g.black_id is None]
    assert len(byes) == 3 and len(set(byes)) == 3  # one bye per round, never twice


def test_swiss_withdrawn_player_is_not_paired(tournament_service, user_repo):
    ratings = {"u1": 1500, "u2": 1400, "u3": 1300, "u4": 1200, "u5": 1100}
    tournament = open_swiss(tournament_service, user_repo, ratings, num_rounds=2)
    tournament_service.withdraw_player(tournament.id, "u2")
    tournament_service.start_tournament(tournament.id)

    games = tournament_service.pair_current_round(tournament.id)

    # 4 active players: u1 v u4 and u3 v u5, no bye, and u2 is nowhere.
    assert {frozenset((g.white_id, g.black_id)) for g in games} == {
        frozenset(("u1", "u4")), frozenset(("u3", "u5")),
    }


def test_swiss_unknown_player_raises_and_saves_nothing(tournament_service, user_repo, game_repo):
    tournament = started_swiss(tournament_service, user_repo, {"u1": 1500, "u2": 1400})
    stored = tournament_service.get_tournament(tournament.id)
    stored.player_ids.append("ghost")  # registered, but not a real user
    tournament_service.repository.update(stored)

    with pytest.raises(ValueError, match="no user with id 'ghost'"):
        tournament_service.pair_current_round(tournament.id)

    assert game_repo.load_all() == []


# ---------- Swiss round limit (issue #35) ----------

@pytest.mark.parametrize("players, rounds", [(2, 1), (3, 1), (4, 2), (7, 3), (16, 8)])
def test_max_swiss_rounds_is_half_the_players_rounded_down(players, rounds):
    assert max_swiss_rounds(players) == rounds


def test_create_swiss_accepts_rounds_up_to_the_limit(tournament_service):
    tournament = tournament_service.create_tournament(
        name="Open", organizer_id="o1", format="swiss", max_players=8, num_rounds=4,
    )

    assert tournament.num_rounds == 4


def test_create_swiss_refuses_too_many_rounds_and_saves_nothing(tournament_service, tournament_repo):
    with pytest.raises(ValueError, match="8 players can have at most 4 rounds"):
        tournament_service.create_tournament(
            name="Open", organizer_id="o1", format="swiss", max_players=8, num_rounds=5,
        )

    assert tournament_repo.load_all() == []


def test_create_swiss_with_too_few_places_gives_the_models_message(tournament_service):
    # The model's "at least 2 players" check comes before the round limit.
    with pytest.raises(ValueError, match="max_players"):
        tournament_service.create_tournament(
            name="Open", organizer_id="o1", format="swiss", max_players=1, num_rounds=1,
        )


def test_round_robin_is_not_affected_by_the_swiss_limit(tournament_service):
    tournament = tournament_service.create_tournament(
        name="RR", organizer_id="o1", format="round_robin", max_players=4,
    )

    assert tournament.total_rounds == 0  # no players yet; derived from players later


def test_start_swiss_checks_rounds_against_the_players_who_registered(tournament_service, user_repo):
    # Room for 10 players and 5 rounds, but only 6 signed up: 5 rounds would need 10.
    tournament = open_swiss_with_players(tournament_service, user_repo, 6, max_players=10, num_rounds=5)

    with pytest.raises(ValueError, match="5 Swiss rounds need at least 10 players, but only 6 registered"):
        tournament_service.start_tournament(tournament.id)

    stored = tournament_service.get_tournament(tournament.id)
    assert stored.status == TournamentStatus.REGISTRATION_OPEN  # nothing changed


def test_start_swiss_works_with_enough_players(tournament_service, user_repo):
    tournament = open_swiss_with_players(tournament_service, user_repo, 6, max_players=10, num_rounds=3)

    started = tournament_service.start_tournament(tournament.id)

    assert started.status == TournamentStatus.IN_PROGRESS


def test_start_swiss_does_not_count_withdrawn_players(tournament_service, user_repo):
    tournament = open_swiss_with_players(tournament_service, user_repo, 6, max_players=10, num_rounds=3)
    tournament_service.withdraw_player(tournament.id, "u6")  # 5 left: at most 2 rounds

    with pytest.raises(ValueError, match="only 5 registered"):
        tournament_service.start_tournament(tournament.id)


def test_start_round_robin_is_not_affected_by_the_swiss_limit(tournament_service, user_repo):
    tournament = tournament_service.create_tournament(
        name="RR", organizer_id="o1", format="round_robin", max_players=3,
    )
    tournament_service.open_registration(tournament.id)
    for player_id in ("a", "b", "c"):
        tournament_service.register_player(tournament.id, player_id)

    assert tournament_service.start_tournament(tournament.id).total_rounds == 3


# ---------- Finishing a Swiss early (issue #35) ----------
# Many of these use SIX_PLAYERS, swiss_stuck_after_round_three or
# swiss_played_with_more_rounds from the Helpers section: 6 players who draw
# every game can't pair round 4.

def test_stuck_swiss_really_cannot_pair_round_four(tournament_service, user_repo):
    tournament = swiss_stuck_after_round_three(tournament_service, user_repo)
    tournament_service.advance_round(tournament.id)

    with pytest.raises(NoValidPairingError):
        tournament_service.pair_current_round(tournament.id)


def test_finish_early_after_a_complete_round_when_next_round_cannot_be_paired(
    tournament_service, user_repo
):
    tournament = swiss_stuck_after_round_three(tournament_service, user_repo)

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 3  # the last round that was played
    assert tournament_service.get_tournament(tournament.id) == finished


def test_finish_early_after_advancing_to_a_round_that_cannot_be_paired(
    tournament_service, user_repo, game_repo
):
    tournament = swiss_stuck_after_round_three(tournament_service, user_repo)
    tournament_service.advance_round(tournament.id)  # now round 4, which can't be paired

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 3  # back to the last round that was played
    assert game_repo.list_by_tournament(tournament.id, round=4) == []


def test_finish_early_needs_every_result_of_the_current_round(tournament_service, user_repo):
    tournament = swiss_stuck_after_round_three(tournament_service, user_repo)
    game = next(
        g for g in tournament_service.game_repository.list_by_tournament(tournament.id, round=3)
        if g.black_id is not None
    )
    game.result = None  # pretend this result hasn't been entered yet
    tournament_service.game_repository.update(game)

    with pytest.raises(ValueError, match="1 game\\(s\\) in round 3 have no result yet"):
        tournament_service.finish_tournament(tournament.id)
    assert tournament_service.get_tournament(tournament.id).status == TournamentStatus.IN_PROGRESS


def test_swiss_cannot_finish_early_when_the_next_round_can_be_paired(tournament_service, user_repo):
    ratings = {f"u{n}": 2000 - 10 * n for n in range(1, 9)}  # 8 players, 4 rounds
    tournament = started_swiss(tournament_service, user_repo, ratings)
    complete_current_round(tournament_service, tournament.id)

    with pytest.raises(ValueError, match="round 1 of 4 is not the last round"):
        tournament_service.finish_tournament(tournament.id)
    assert tournament_service.get_tournament(tournament.id).status == TournamentStatus.IN_PROGRESS


def test_unknown_player_is_not_a_reason_to_finish_early(tournament_service, user_repo):
    ratings = {f"u{n}": 2000 - 10 * n for n in range(1, 5)}  # 4 players, 2 rounds
    tournament = started_swiss(tournament_service, user_repo, ratings)
    complete_current_round(tournament_service, tournament.id)
    stored = tournament_service.get_tournament(tournament.id)
    stored.player_ids.append("ghost")  # registered, but not a real user
    tournament_service.repository.update(stored)

    with pytest.raises(ValueError, match="no user with id 'ghost'"):
        tournament_service.finish_tournament(tournament.id)
    assert tournament_service.get_tournament(tournament.id).status == TournamentStatus.IN_PROGRESS


def test_normal_swiss_finish_does_not_try_to_pair_another_round(tournament_service, user_repo):
    ratings = {f"u{n}": 2000 - 10 * n for n in range(1, 5)}  # 4 players, 2 rounds
    tournament = started_swiss(tournament_service, user_repo, ratings)
    play_all_rounds(tournament_service, tournament)
    stored = tournament_service.get_tournament(tournament.id)
    stored.player_ids.append("ghost")  # would break pairing, but no pairing is needed
    tournament_service.repository.update(stored)

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 2


def test_finish_early_after_advancing_to_a_stuck_round_that_is_not_the_last(
    tournament_service, user_repo
):
    tournament = swiss_stuck_after_round_three(tournament_service, user_repo, num_rounds=5)
    tournament_service.advance_round(tournament.id)  # round 4 of 5, which can't be paired

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 3


def test_finish_early_with_an_odd_number_of_players(tournament_service, user_repo):
    # 7 players where black always wins get stuck in round 6 (byes included).
    ratings = {f"u{n}": 2000 - 10 * n for n in range(1, 8)}
    tournament = swiss_played_with_more_rounds(
        tournament_service, user_repo, ratings, num_rounds=6, played=5, result="0-1"
    )

    finished = tournament_service.finish_tournament(tournament.id)

    assert finished.status == TournamentStatus.FINISHED
    assert finished.current_round == 5


def test_swiss_last_round_that_can_be_paired_must_still_be_played(tournament_service, user_repo):
    ratings = {f"u{n}": 2000 - 10 * n for n in range(1, 5)}  # 4 players, 2 rounds
    tournament = started_swiss(tournament_service, user_repo, ratings)
    complete_current_round(tournament_service, tournament.id)
    tournament_service.advance_round(tournament.id)  # round 2, the last, not paired yet

    with pytest.raises(ValueError, match="round 2 has not been paired yet"):
        tournament_service.finish_tournament(tournament.id)
    assert tournament_service.get_tournament(tournament.id).current_round == 2


def test_swiss_missing_results_before_the_last_round_still_say_not_the_last_round(
    tournament_service, user_repo
):
    ratings = {f"u{n}": 2000 - 10 * n for n in range(1, 9)}  # 8 players, 4 rounds
    tournament = started_swiss(tournament_service, user_repo, ratings)
    tournament_service.pair_current_round(tournament.id)  # no results entered

    with pytest.raises(ValueError, match="round 1 of 4 is not the last round"):
        tournament_service.finish_tournament(tournament.id)
